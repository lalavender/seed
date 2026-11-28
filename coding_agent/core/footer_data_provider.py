"""Git branch and extension status data.

``node:fs.watchFile``/``unwatchFile`` have no port in ``utils/fs_watch.py``
(which only offers the ``watch`` equivalent), so the stat-polling listener used
on WSL paths is implemented here with a small daemon thread.
"""

import asyncio
import os
import re
import sys
import threading
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, Protocol

from ..utils.child_process import spawn_process_sync
from ..utils.fs_watch import (
    FS_WATCH_RETRY_DELAY_MS,
    close_watcher,
    watch_with_error_handler,
)


class GitPaths(Protocol):
    repoDir: str  # noqa: N815 - GitPaths 协议字段名
    commonGitDir: str  # noqa: N815 - GitPaths 协议字段名
    headPath: str  # noqa: N815 - GitPaths 协议字段名


def _exists(path: str) -> bool:
    return os.path.exists(path)


def find_git_paths(cwd: str) -> dict[str, str] | None:
    """Find git metadata paths by walking up from cwd (dirs and worktrees)."""
    dir = cwd
    while True:
        git_path = os.path.join(dir, ".git")
        if _exists(git_path):
            try:
                if os.path.isfile(git_path):
                    with open(git_path, encoding="utf8") as file:
                        content = file.read().strip()
                    if content.startswith("gitdir: "):
                        git_dir = os.path.normpath(
                            os.path.join(dir, content[8:].strip())
                        )
                        head_path = os.path.join(git_dir, "HEAD")
                        if not _exists(head_path):
                            return None
                        common_dir_path = os.path.join(git_dir, "commondir")
                        if _exists(common_dir_path):
                            with open(common_dir_path, encoding="utf8") as file:
                                common_git_dir = os.path.normpath(
                                    os.path.join(git_dir, file.read().strip())
                                )
                        else:
                            common_git_dir = git_dir
                        return {
                            "repoDir": dir,
                            "commonGitDir": common_git_dir,
                            "headPath": head_path,
                        }
                elif os.path.isdir(git_path):
                    head_path = os.path.join(git_path, "HEAD")
                    if not _exists(head_path):
                        return None
                    return {
                        "repoDir": dir,
                        "commonGitDir": git_path,
                        "headPath": head_path,
                    }
            except OSError:
                return None
        parent = os.path.dirname(dir)
        if parent == dir:
            return None
        dir = parent


def resolve_branch_with_git_sync(repo_dir: str) -> str | None:
    """Ask git for the current branch; ``None`` on detached HEAD or no git."""
    result = spawn_process_sync(
        "git",
        ["--no-optional-locks", "symbolic-ref", "--quiet", "--short", "HEAD"],
        {"cwd": repo_dir, "encoding": "utf8", "stdio": ["ignore", "pipe", "ignore"]},
    )
    branch = (result.get("stdout") or "").strip() if result.get("status") == 0 else ""
    return branch or None


async def resolve_branch_with_git_async(repo_dir: str) -> str | None:
    """Ask git for the current branch asynchronously; ``None`` on failure."""
    try:
        process = await asyncio.create_subprocess_exec(
            "git",
            "--no-optional-locks",
            "symbolic-ref",
            "--quiet",
            "--short",
            "HEAD",
            cwd=repo_dir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await process.communicate()
    except OSError, NotImplementedError:
        return None
    if process.returncode != 0:
        return None
    branch = stdout.decode("utf8", "replace").strip()
    return branch or None


def is_wsl_environment() -> bool:
    return sys.platform.startswith("linux") and bool(
        os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP")
    )


def is_windows_mounted_repo_path(repo_dir: str) -> bool:
    return re.match(r"^/mnt/[a-z](?:/|$)", repo_dir, re.IGNORECASE) is not None


def should_poll_git_head(repo_dir: str) -> bool:
    return is_wsl_environment() and is_windows_mounted_repo_path(repo_dir)


class _FilePoller:
    """``fs.watchFile`` equivalent: stat polling that reports(mtime, ctime, size)."""

    def __init__(
        self, path: str, interval_ms: int, listener: Callable[[Any, Any], None]
    ) -> None:
        self.path = path
        self.listener = listener
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, args=(interval_ms / 1000,), daemon=True
        )
        self._thread.start()

    def _stats(self) -> os.stat_result | None:
        try:
            return os.stat(self.path)
        except OSError:
            return None

    def _run(self, interval: float) -> None:
        previous = self._previous
        while not self._stop.wait(interval):
            current = self._stats()
            if current is None or previous is None:
                previous = current
                continue
            if (
                current.st_mtime_ns != previous.st_mtime_ns
                or current.st_ctime_ns != previous.st_ctime_ns
                or current.st_size != previous.st_size
            ):
                with suppress(Exception):  # 监听器异常不影响轮询
                    self.listener(current, previous)
                previous = current

    def close(self) -> None:
        self._stop.set()


class FooterDataProvider:
    """Git branch plus extension statuses - data extensions cannot read otherwise."""

    WATCH_DEBOUNCE_MS = 500

    def __init__(self, cwd: str) -> None:
        self.cwd = cwd
        self.extensionStatuses: dict[str, str] = {}
        self.cachedBranch: str | None = None  # ``undefined`` sentinel below
        self._branchResolved = False
        self.gitPaths: dict[str, str] | None = None
        self.headWatcher: Any = None
        self.headWatchFilePath: str | None = None
        self.headWatchFileListener: _FilePoller | None = None
        self.reftableWatcher: Any = None
        self.reftableTablesListWatcher: Any = None
        self.reftableTablesListPath: str | None = None
        self.reftableTablesListWatcherRef: _FilePoller | None = None
        self.branchChangeCallbacks: set[Callable[[], None]] = set()
        self.availableProviderCount = 0
        self.refreshTimer: threading.Timer | None = None
        self.gitWatcherRetryTimer: threading.Timer | None = None
        self.refreshInFlight = False
        self.refreshPending = False
        self.disposed = False

        self.gitPaths = find_git_paths(cwd)
        self.setup_git_watcher()

    # -- public surface -------------------------------------------------------

    def getGitBranch(self) -> str | None:  # noqa: N802 - ReadonlyFooterDataProvider 协议方法名
        """Current git branch, ``None`` if not in a repo, ``"detached"`` if detached."""
        if not self._branchResolved:
            self.cachedBranch = self.resolve_git_branch_sync()
            self._branchResolved = True
        return self.cachedBranch

    def getExtensionStatuses(self) -> dict[str, str]:  # noqa: N802 - ReadonlyFooterDataProvider 协议方法名
        """Extension status texts set via ``ctx.ui.setStatus()``."""
        return self.extensionStatuses

    def onBranchChange(self, callback: Callable[[], None]) -> Callable[[], None]:  # noqa: N802 - ReadonlyFooterDataProvider 协议方法名
        """Subscribe to git branch changes; returns an unsubscribe function."""
        self.branchChangeCallbacks.add(callback)

        def unsubscribe() -> None:
            self.branchChangeCallbacks.discard(callback)

        return unsubscribe

    def set_extension_status(self, key: str, text: str | None) -> None:
        if text is None:
            self.extensionStatuses.pop(key, None)
        else:
            self.extensionStatuses[key] = text

    def clear_extension_statuses(self) -> None:
        self.extensionStatuses.clear()

    def getAvailableProviderCount(self) -> int:  # noqa: N802 - ReadonlyFooterDataProvider 协议方法名
        return self.availableProviderCount

    def set_available_provider_count(self, count: int) -> None:
        self.availableProviderCount = count

    def set_cwd(self, cwd: str) -> None:
        if self.cwd == cwd:
            return

        self.cwd = cwd
        if self.refreshTimer is not None:
            self.refreshTimer.cancel()
            self.refreshTimer = None
        self.clear_git_watchers()
        self.cachedBranch = None
        self._branchResolved = False
        self.gitPaths = find_git_paths(cwd)
        self.setup_git_watcher()
        self.notify_branch_change()

    def dispose(self) -> None:
        self.disposed = True
        if self.refreshTimer is not None:
            self.refreshTimer.cancel()
            self.refreshTimer = None
        self.clear_git_watchers()
        self.branchChangeCallbacks.clear()

    # -- internals ------------------------------------------------------------

    def notify_branch_change(self) -> None:
        for callback in list(self.branchChangeCallbacks):
            callback()

    def schedule_refresh(self) -> None:
        if self.disposed or self.refreshTimer is not None:
            return
        if self.refreshInFlight:
            self.refreshPending = True
            return
        self.refreshTimer = threading.Timer(
            self.WATCH_DEBOUNCE_MS / 1000, self._on_refresh_timer
        )
        self.refreshTimer.daemon = True
        self.refreshTimer.start()

    def _on_refresh_timer(self) -> None:
        self.refreshTimer = None
        threading.Thread(target=self._run_refresh_thread, daemon=True).start()

    def _run_refresh_thread(self) -> None:
        with suppress(RuntimeError, OSError):
            asyncio.run(self.refresh_git_branch_async())

    async def refresh_git_branch_async(self) -> None:
        if self.disposed:
            return
        if self.refreshInFlight:
            self.refreshPending = True
            return

        self.refreshInFlight = True
        try:
            next_branch = await self.resolve_git_branch_async()
            if self.disposed:
                return
            if self._branchResolved and self.cachedBranch != next_branch:
                self.cachedBranch = next_branch
                self._branchResolved = True
                self.notify_branch_change()
                return
            self.cachedBranch = next_branch
            self._branchResolved = True
        finally:
            self.refreshInFlight = False
            if self.refreshPending and not self.disposed:
                self.refreshPending = False
                self.schedule_refresh()

    def resolve_git_branch_sync(self) -> str | None:
        try:
            if not self.gitPaths:
                return None
            with open(self.gitPaths["headPath"], encoding="utf8") as file:
                content = file.read().strip()
            if content.startswith("ref: refs/heads/"):
                branch = content[16:]
                if branch == ".invalid":
                    return (
                        resolve_branch_with_git_sync(self.gitPaths["repoDir"])
                        or "detached"
                    )
                return branch
            return "detached"
        except OSError:
            return None

    async def resolve_git_branch_async(self) -> str | None:
        try:
            if not self.gitPaths:
                return None
            content = (
                await asyncio.to_thread(
                    Path(self.gitPaths["headPath"]).read_text, encoding="utf8"
                )
            ).strip()
            if content.startswith("ref: refs/heads/"):
                branch = content[16:]
                if branch == ".invalid":
                    return (
                        await resolve_branch_with_git_async(self.gitPaths["repoDir"])
                        or "detached"
                    )
                return branch
            return "detached"
        except OSError:
            return None

    def clear_git_watchers(self) -> None:
        close_watcher(self.headWatcher)
        self.headWatcher = None
        if self.headWatchFilePath and self.headWatchFileListener:
            self.headWatchFileListener.close()
            self.headWatchFilePath = None
            self.headWatchFileListener = None
        close_watcher(self.reftableWatcher)
        self.reftableWatcher = None
        close_watcher(self.reftableTablesListWatcher)
        self.reftableTablesListWatcher = None
        if self.reftableTablesListPath:
            if self.reftableTablesListWatcherRef is not None:
                self.reftableTablesListWatcherRef.close()
                self.reftableTablesListWatcherRef = None
            self.reftableTablesListPath = None
        if self.gitWatcherRetryTimer is not None:
            self.gitWatcherRetryTimer.cancel()
            self.gitWatcherRetryTimer = None

    def schedule_git_watcher_retry(self) -> None:
        if self.disposed or self.gitWatcherRetryTimer is not None:
            return
        self.gitWatcherRetryTimer = threading.Timer(
            FS_WATCH_RETRY_DELAY_MS / 1000, self._on_git_watcher_retry
        )
        self.gitWatcherRetryTimer.daemon = True
        self.gitWatcherRetryTimer.start()

    def _on_git_watcher_retry(self) -> None:
        self.gitWatcherRetryTimer = None
        self.setup_git_watcher()

    def handle_git_watcher_error(self) -> None:
        self.clear_git_watchers()
        self.schedule_git_watcher_retry()

    def setup_git_watcher(self) -> None:
        self.clear_git_watchers()
        if not self.gitPaths:
            return

        poll_git_head = should_poll_git_head(self.gitPaths["repoDir"])

        # Watch the directory containing HEAD, not HEAD itself: git replaces the
        # inode atomically and a watch on the file would stop firing.
        self.headWatcher = watch_with_error_handler(
            os.path.dirname(self.gitPaths["headPath"]),
            lambda _event_type, filename: (
                self.schedule_refresh() if not filename or filename == "HEAD" else None
            ),
            lambda: self.handle_git_watcher_error(),
        )
        if poll_git_head:
            self.headWatchFilePath = self.gitPaths["headPath"]
            self.headWatchFileListener = _FilePoller(
                self.headWatchFilePath,
                1000,
                lambda _current, _previous: self.schedule_refresh(),
            )
        if self.headWatcher is None and not poll_git_head:
            return

        # In reftable repos, branch switches update the reftable directory instead.
        reftable_dir = os.path.join(self.gitPaths["commonGitDir"], "reftable")
        if _exists(reftable_dir):
            self.reftableWatcher = watch_with_error_handler(
                reftable_dir,
                lambda *_args: self.schedule_refresh(),
                lambda: self.handle_git_watcher_error(),
            )
            if self.reftableWatcher is None:
                return

            tables_list_path = os.path.join(reftable_dir, "tables.list")
            if _exists(tables_list_path):
                self.reftableTablesListPath = tables_list_path
                self.reftableTablesListWatcher = watch_with_error_handler(
                    tables_list_path,
                    lambda *_args: self.schedule_refresh(),
                    lambda: self.handle_git_watcher_error(),
                )
                if self.reftableTablesListWatcher is None:
                    return
                self.reftableTablesListWatcherRef = _FilePoller(
                    tables_list_path,
                    250,
                    lambda _current, _previous: self.schedule_refresh(),
                )


class ReadonlyFooterDataProviderProtocol(Protocol):
    """Read-only view for extensions (excludes the internal setters)."""

    def getGitBranch(self) -> str | None: ...  # noqa: N802 - ReadonlyFooterDataProvider 协议方法名
    def getExtensionStatuses(self) -> dict[str, str]: ...  # noqa: N802 - ReadonlyFooterDataProvider 协议方法名
    def getAvailableProviderCount(self) -> int: ...  # noqa: N802 - ReadonlyFooterDataProvider 协议方法名
    def onBranchChange(self, callback: Callable[[], None]) -> Callable[[], None]: ...  # noqa: N802 - ReadonlyFooterDataProvider 协议方法名


ReadonlyFooterDataProvider = ReadonlyFooterDataProviderProtocol

"""路径、快捷键、资源元数据与会话目录。"""

import asyncio
import fnmatch
import json
import os
import re
import sys
import threading
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal, Protocol, Required, TypedDict, TypeGuard

from agent.types import ThinkingLevel
from ai.model.thinking import models_are_equal
from ai.providers.schema.model import MODEL_THINKING_LEVELS
from ai.types import ModelThinkingLevel
from coding_agent.source_info import (
    SourceInfo,
    SourceInfoOptions,
    create_source_info,
    create_synthetic_source_info,
)

__all__ = [
    "SourceInfo",
    "SourceInfoOptions",
    "create_source_info",
    "create_synthetic_source_info",
]
from coding_agent.utils.git import IgnoreMatcher
from coding_agent.utils.paths import to_posix_path
from ui.tui import (
    TUI_KEYBINDINGS,
    Keybinding,  # noqa: F401 - 为兼容保留的重新导出
    KeybindingDefinition,
    KeybindingsConfig,
)
from ui.tui import (
    KeybindingsManager as TuiKeybindingsManager,
)

from ..app_config import APP_NAME, DEFAULT_THINKING_LEVEL, get_agent_dir
from ..app_config import get_sessions_dir as get_sessions_dir
from ..utils.fs_watch import (
    FS_WATCH_RETRY_DELAY_MS,
    close_watcher,
    watch_with_error_handler,
)
from ..utils.paths import resolve_path
from ..utils.shell import spawn_process_sync
from ..utils.text import chalk


class SessionDirs(Protocol):
    """判断默认目录所需的最小会话视图。"""

    def get_cwd(self) -> str: ...
    def get_session_dir(self) -> str: ...


def get_default_session_dir_path(cwd: str, agent_dir: str | None = None) -> str:
    """返回某个 cwd 对应的默认会话目录。"""
    resolved_cwd = resolve_path(cwd)
    resolved_agent_dir = resolve_path(agent_dir or get_agent_dir())
    safe_path = (
        "--" + re.sub(r"[/\\:]", "-", re.sub(r"^[/\\]", "", resolved_cwd)) + "--"
    )
    return str(Path(resolved_agent_dir) / "sessions" / safe_path)


def get_default_session_dir(cwd: str, agent_dir: str | None = None) -> str:
    """返回并确保默认会话目录存在。"""
    session_dir = get_default_session_dir_path(cwd, agent_dir)
    Path(session_dir).mkdir(parents=True, exist_ok=True)
    return session_dir


def uses_default_session_dir(session_manager: SessionDirs) -> bool:
    """判断会话管理器是否位于当前 cwd 的默认目录。"""
    return session_manager.get_session_dir() == get_default_session_dir_path(
        session_manager.get_cwd()
    )


class SessionCwdIssue(TypedDict, total=False):
    """缺失工作目录的会话信息。"""

    sessionFile: str
    sessionCwd: str
    fallbackCwd: str


class SessionCwdSource(Protocol):
    """提供当前工作目录与会话文件的来源。"""

    def get_cwd(self) -> str: ...

    def get_session_file(self) -> str | None: ...


def get_missing_session_cwd_issue(
    session_manager: SessionCwdSource,
    fallback_cwd: str,
) -> SessionCwdIssue | None:
    """返回工作目录缺失问题；目录正常或没有会话文件时返回 ``None``。"""
    session_file = session_manager.get_session_file()
    if not session_file:
        return None

    session_cwd = session_manager.get_cwd()
    if not session_cwd or os.path.exists(session_cwd):
        return None

    return SessionCwdIssue(
        sessionFile=session_file, sessionCwd=session_cwd, fallbackCwd=fallback_cwd
    )


def format_missing_session_cwd_error(issue: SessionCwdIssue) -> str:
    """格式化错误信息，包含会话文件路径。"""
    session_file = (
        f"\nSession file: {issue['sessionFile']}" if issue.get("sessionFile") else ""
    )
    return (
        f"Stored session working directory does not exist: {issue['sessionCwd']}{session_file}\n"
        f"Current working directory: {issue['fallbackCwd']}"
    )


def format_missing_session_cwd_prompt(issue: SessionCwdIssue) -> str:
    """格式化提示用户继续使用当前目录的文本。"""
    return (
        f"cwd from session file does not exist\n{issue['sessionCwd']}\n\n"
        f"continue in current cwd\n{issue['fallbackCwd']}"
    )


class MissingSessionCwdError(RuntimeError):
    """会话记录中的工作目录已不存在。"""

    def __init__(self, issue: SessionCwdIssue) -> None:
        super().__init__(format_missing_session_cwd_error(issue))
        self.name = "MissingSessionCwdError"
        self.issue = issue


def assert_session_cwd_exists(
    session_manager: SessionCwdSource, fallback_cwd: str
) -> None:
    """目录缺失时抛出 :class:`MissingSessionCwdError`。"""
    issue = get_missing_session_cwd_issue(session_manager, fallback_cwd)
    if issue:
        raise MissingSessionCwdError(issue)


AppKeybinding = str  # 应用层 keybinding id

KEYBINDINGS: dict[str, KeybindingDefinition] = {
    **TUI_KEYBINDINGS,
    "app.interrupt": KeybindingDefinition("escape", "Cancel or abort"),
    "app.clear": KeybindingDefinition("ctrl+c", "Clear editor"),
    "app.exit": KeybindingDefinition("ctrl+d", "Exit when editor is empty"),
    "app.suspend": KeybindingDefinition(
        [] if sys.platform == "win32" else "ctrl+z",
        "Suspend to background",
    ),
    "app.thinking.cycle": KeybindingDefinition("shift+tab", "Cycle thinking level"),
    "app.model.cycleForward": KeybindingDefinition("ctrl+p", "Cycle to next model"),
    "app.model.cycleBackward": KeybindingDefinition(
        "shift+ctrl+p", "Cycle to previous model"
    ),
    "app.model.select": KeybindingDefinition("ctrl+l", "Open model selector"),
    "app.tools.expand": KeybindingDefinition("ctrl+o", "Toggle tool output"),
    "app.thinking.toggle": KeybindingDefinition("ctrl+t", "Toggle thinking blocks"),
    "app.session.toggleNamedFilter": KeybindingDefinition(
        "ctrl+n", "Toggle named session filter"
    ),
    "app.editor.external": KeybindingDefinition("ctrl+g", "Open external editor"),
    "app.message.followUp": KeybindingDefinition(
        "alt+enter", "Queue follow-up message"
    ),
    "app.message.dequeue": KeybindingDefinition("alt+up", "Restore queued messages"),
    "app.clipboard.pasteImage": KeybindingDefinition(
        "alt+v" if sys.platform == "win32" else "ctrl+v",
        "Paste image from clipboard",
    ),
    "app.session.new": KeybindingDefinition([], "Start a new session"),
    "app.session.tree": KeybindingDefinition([], "Open session tree"),
    "app.session.fork": KeybindingDefinition([], "Fork current session"),
    "app.session.resume": KeybindingDefinition([], "Resume a session"),
    "app.tree.foldOrUp": KeybindingDefinition(
        ["ctrl+left", "alt+left"], "Fold tree branch or move up"
    ),
    "app.tree.unfoldOrDown": KeybindingDefinition(
        ["ctrl+right", "alt+right"], "Unfold tree branch or move down"
    ),
    "app.tree.editLabel": KeybindingDefinition("shift+l", "Edit tree label"),
    "app.tree.toggleLabelTimestamp": KeybindingDefinition(
        "shift+t", "Toggle tree label timestamps"
    ),
    "app.session.togglePath": KeybindingDefinition(
        "ctrl+p", "Toggle session path display"
    ),
    "app.session.toggleSort": KeybindingDefinition(
        "ctrl+s", "Toggle session sort mode"
    ),
    "app.session.rename": KeybindingDefinition("ctrl+r", "Rename session"),
    "app.session.delete": KeybindingDefinition("ctrl+d", "Delete session"),
    "app.session.deleteNoninvasive": KeybindingDefinition(
        "ctrl+backspace", "Delete session when query is empty"
    ),
    "app.models.save": KeybindingDefinition("ctrl+s", "Save model selection"),
    "app.models.enableAll": KeybindingDefinition("ctrl+a", "Enable all models"),
    "app.models.clearAll": KeybindingDefinition("ctrl+x", "Clear all models"),
    "app.models.toggleProvider": KeybindingDefinition(
        "ctrl+p", "Toggle all models for provider"
    ),
    "app.models.reorderUp": KeybindingDefinition("alt+up", "Move model up in order"),
    "app.models.reorderDown": KeybindingDefinition(
        "alt+down", "Move model down in order"
    ),
    "app.tree.filter.default": KeybindingDefinition(
        "ctrl+d", "Tree filter: default view"
    ),
    "app.tree.filter.noTools": KeybindingDefinition(
        "ctrl+t", "Tree filter: hide tool results"
    ),
    "app.tree.filter.userOnly": KeybindingDefinition(
        "ctrl+u", "Tree filter: user messages only"
    ),
    "app.tree.filter.labeledOnly": KeybindingDefinition(
        "ctrl+l", "Tree filter: labeled entries only"
    ),
    "app.tree.filter.all": KeybindingDefinition(
        "ctrl+a", "Tree filter: show all entries"
    ),
    "app.tree.filter.cycleForward": KeybindingDefinition(
        "ctrl+o", "Tree filter: cycle forward"
    ),
    "app.tree.filter.cycleBackward": KeybindingDefinition(
        "shift+ctrl+o", "Tree filter: cycle backward"
    ),
}

KEYBINDING_NAME_MIGRATIONS: dict[str, str] = {
    "cursorUp": "tui.editor.cursorUp",
    "cursorDown": "tui.editor.cursorDown",
    "cursorLeft": "tui.editor.cursorLeft",
    "cursorRight": "tui.editor.cursorRight",
    "cursorWordLeft": "tui.editor.cursorWordLeft",
    "cursorWordRight": "tui.editor.cursorWordRight",
    "cursorLineStart": "tui.editor.cursorLineStart",
    "cursorLineEnd": "tui.editor.cursorLineEnd",
    "jumpForward": "tui.editor.jumpForward",
    "jumpBackward": "tui.editor.jumpBackward",
    "pageUp": "tui.editor.pageUp",
    "pageDown": "tui.editor.pageDown",
    "deleteCharBackward": "tui.editor.deleteCharBackward",
    "deleteCharForward": "tui.editor.deleteCharForward",
    "deleteWordBackward": "tui.editor.deleteWordBackward",
    "deleteWordForward": "tui.editor.deleteWordForward",
    "deleteToLineStart": "tui.editor.deleteToLineStart",
    "deleteToLineEnd": "tui.editor.deleteToLineEnd",
    "yank": "tui.editor.yank",
    "yankPop": "tui.editor.yankPop",
    "undo": "tui.editor.undo",
    "newLine": "tui.input.newLine",
    "submit": "tui.input.submit",
    "tab": "tui.input.tab",
    "copy": "tui.input.copy",
    "selectUp": "tui.select.up",
    "selectDown": "tui.select.down",
    "selectPageUp": "tui.select.pageUp",
    "selectPageDown": "tui.select.pageDown",
    "selectConfirm": "tui.select.confirm",
    "selectCancel": "tui.select.cancel",
    "interrupt": "app.interrupt",
    "clear": "app.clear",
    "exit": "app.exit",
    "suspend": "app.suspend",
    "cycleThinkingLevel": "app.thinking.cycle",
    "cycleModelForward": "app.model.cycleForward",
    "cycleModelBackward": "app.model.cycleBackward",
    "selectModel": "app.model.select",
    "expandTools": "app.tools.expand",
    "toggleThinking": "app.thinking.toggle",
    "toggleSessionNamedFilter": "app.session.toggleNamedFilter",
    "externalEditor": "app.editor.external",
    "followUp": "app.message.followUp",
    "dequeue": "app.message.dequeue",
    "pasteImage": "app.clipboard.pasteImage",
    "newSession": "app.session.new",
    "tree": "app.session.tree",
    "fork": "app.session.fork",
    "resume": "app.session.resume",
    "treeFoldOrUp": "app.tree.foldOrUp",
    "treeUnfoldOrDown": "app.tree.unfoldOrDown",
    "treeEditLabel": "app.tree.editLabel",
    "treeToggleLabelTimestamp": "app.tree.toggleLabelTimestamp",
    "toggleSessionPath": "app.session.togglePath",
    "toggleSessionSort": "app.session.toggleSort",
    "renameSession": "app.session.rename",
    "deleteSession": "app.session.delete",
    "deleteSessionNoninvasive": "app.session.deleteNoninvasive",
}


def is_record(value: object) -> TypeGuard[dict[Any, Any]]:
    return isinstance(value, dict)


def is_legacy_keybinding_name(key: str) -> bool:
    return key in KEYBINDING_NAME_MIGRATIONS


def to_keybindings_config(value: object) -> KeybindingsConfig:
    if not is_record(value):
        return {}

    config: KeybindingsConfig = {}
    for key, binding in value.items():  # type: ignore[union-attr]
        if isinstance(binding, str):
            config[key] = binding
            continue
        if isinstance(binding, list) and all(
            isinstance(entry, str) for entry in binding
        ):
            config[key] = list(binding)
    return config


def migrate_keybindings_config(raw_config: dict[str, Any]) -> dict[str, Any]:
    config: dict[str, Any] = {}
    migrated = False

    for key, value in raw_config.items():
        next_key = (
            KEYBINDING_NAME_MIGRATIONS[key] if is_legacy_keybinding_name(key) else key
        )
        if next_key != key:
            migrated = True
        if key != next_key and next_key in raw_config:
            migrated = True
            continue
        config[next_key] = value

    return {"config": order_keybindings_config(config), "migrated": migrated}


def order_keybindings_config(config: dict[str, Any]) -> dict[str, Any]:
    ordered: dict[str, Any] = {}
    for keybinding in KEYBINDINGS:
        if keybinding in config:
            ordered[keybinding] = config[keybinding]

    extras = sorted(key for key in config if key not in ordered)
    for key in extras:
        ordered[key] = config[key]

    return ordered


def load_raw_config(path: str) -> dict[str, Any] | None:
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as file:
            parsed = json.load(file)
        return parsed if is_record(parsed) else None
    except OSError, ValueError:
        return None


class KeybindingsManager(TuiKeybindingsManager):
    """App keybindings manager with file-backed user bindings."""

    def __init__(
        self,
        user_bindings: KeybindingsConfig | None = None,
        config_path: str | None = None,
    ) -> None:
        super().__init__(KEYBINDINGS, user_bindings or {})
        self._configPath = config_path

    @staticmethod
    def create(agent_dir: str | None = None) -> KeybindingsManager:
        agent_dir = agent_dir if agent_dir is not None else get_agent_dir()
        config_path = os.path.join(agent_dir, "keybindings.json")
        user_bindings = KeybindingsManager._load_from_file(config_path)
        return KeybindingsManager(user_bindings, config_path)

    def reload(self) -> None:
        if not self._configPath:
            return
        self.set_user_bindings(KeybindingsManager._load_from_file(self._configPath))

    def get_effective_config(self) -> KeybindingsConfig:
        return self.get_resolved_bindings()

    @staticmethod
    def _load_from_file(path: str) -> KeybindingsConfig:
        raw_config = load_raw_config(path)
        if not raw_config:
            return {}
        return to_keybindings_config(migrate_keybindings_config(raw_config)["config"])


SlashCommandSource = Literal["extension", "prompt", "skill"]


class SlashCommandInfo(TypedDict, total=False):
    name: str
    description: str | None
    source: SlashCommandSource
    sourceInfo: SourceInfo | None


class BuiltinSlashCommand(TypedDict):
    name: str
    description: str


BUILTIN_SLASH_COMMANDS: list[BuiltinSlashCommand] = [
    {"name": "settings", "description": "Open settings menu"},
    {"name": "model", "description": "Select model (opens selector UI)"},
    {
        "name": "scoped-models",
        "description": "Enable/disable models for Ctrl+P cycling",
    },
    {
        "name": "export",
        "description": "Export session (HTML default, or specify path: .html/.jsonl)",
    },
    {"name": "import", "description": "Import and resume a session from a JSONL file"},
    {"name": "share", "description": "Share session as a secret GitHub gist"},
    {"name": "copy", "description": "Copy last agent message to clipboard"},
    {"name": "name", "description": "Set session display name"},
    {"name": "session", "description": "Show session info and stats"},
    {"name": "changelog", "description": "Show changelog entries"},
    {"name": "hotkeys", "description": "Show all keyboard shortcuts"},
    {"name": "fork", "description": "Create a new fork from a previous user message"},
    {
        "name": "clone",
        "description": "Duplicate the current session at the current position",
    },
    {"name": "tree", "description": "Navigate session tree (switch branches)"},
    {"name": "trust", "description": "Save project trust decision for future sessions"},
    {"name": "login", "description": "Configure provider authentication"},
    {"name": "logout", "description": "Remove provider authentication"},
    {"name": "new", "description": "Start a new session"},
    {"name": "compact", "description": "Manually compact the session context"},
    {"name": "resume", "description": "Resume a different session"},
    {
        "name": "reload",
        "description": "Reload keybindings, extensions, skills, prompts, and themes",
    },
    {"name": "quit", "description": f"Quit {APP_NAME}"},
]


IGNORE_FILE_NAMES = [".gitignore", ".ignore", ".fdignore"]


def prefix_ignore_pattern(line: str, prefix: str) -> str | None:
    trimmed = line.strip()
    if not trimmed:
        return None
    if trimmed.startswith("#") and not trimmed.startswith("\\#"):
        return None

    pattern = line
    negated = False

    if pattern.startswith("!"):
        negated = True
        pattern = pattern[1:]
    elif pattern.startswith("\\!"):
        pattern = pattern[1:]

    pattern = pattern.removeprefix("/")

    prefixed = f"{prefix}{pattern}" if prefix else pattern
    return f"!{prefixed}" if negated else prefixed


def add_ignore_rules(ig: IgnoreMatcher, dir: str, root_dir: str) -> None:
    relative_dir = os.path.relpath(dir, root_dir)
    prefix = (
        f"{to_posix_path(relative_dir)}/"
        if relative_dir and relative_dir != os.curdir
        else ""
    )

    for filename in IGNORE_FILE_NAMES:
        ignore_path = os.path.join(dir, filename)
        if not os.path.exists(ignore_path):
            continue
        try:
            with open(ignore_path, encoding="utf-8") as handle:
                content = handle.read()
            patterns = [
                pattern
                for pattern in (
                    prefix_ignore_pattern(line, prefix)
                    for line in re.split(r"\r?\n", content)
                )
                if pattern
            ]
            if patterns:
                ig.add(patterns)
        except OSError:
            pass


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
        previous = self._stats()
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
        self._state: dict[str, int] = {"available_provider_count": 0}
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
        return self._state["available_provider_count"]

    def set_available_provider_count(self, count: int) -> None:
        self._state["available_provider_count"] = count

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


def is_valid_thinking_level(level: str) -> TypeGuard[ModelThinkingLevel]:
    """判断 ``level`` 是否为受支持的 thinking level。"""
    return level in MODEL_THINKING_LEVELS


default_model_per_provider: dict[str, str] = {
    "amazon-bedrock": "us.anthropic.claude-opus-4-6-v1",
    "ant-ling": "Ring-2.6-1T",
    "anthropic": "claude-opus-4-8",
    "openai": "gpt-5.4",
    "azure-openai-responses": "gpt-5.4",
    "openai-codex": "gpt-5.5",
    "nvidia": "nvidia/nemotron-3-super-120b-a12b",
    "deepseek": "deepseek-v4-pro",
    "google": "gemini-3.1-pro-preview",
    "google-vertex": "gemini-3.1-pro-preview",
    "github-copilot": "gpt-5.4",
    "openrouter": "moonshotai/kimi-k2.6",
    "vercel-ai-gateway": "zai/glm-5.1",
    "xai": "grok-4.20-0309-reasoning",
    "groq": "openai/gpt-oss-120b",
    "cerebras": "zai-glm-4.7",
    "zai": "glm-5.1",
    "zai-coding-cn": "glm-5.1",
    "mistral": "devstral-medium-latest",
    "minimax": "MiniMax-M2.7",
    "minimax-cn": "MiniMax-M2.7",
    "moonshotai": "kimi-k2.6",
    "moonshotai-cn": "kimi-k2.6",
    "huggingface": "moonshotai/Kimi-K2.6",
    "fireworks": "accounts/fireworks/models/kimi-k2p6",
    "together": "moonshotai/Kimi-K2.6",
    "opencode": "kimi-k2.6",
    "opencode-go": "kimi-k2.6",
    "kimi-coding": "kimi-for-coding",
    "cloudflare-workers-ai": "@cf/moonshotai/kimi-k2.6",
    "cloudflare-ai-gateway": "workers-ai/@cf/moonshotai/kimi-k2.6",
    "xiaomi": "mimo-v2.5-pro",
    "xiaomi-token-plan-cn": "mimo-v2.5-pro",
    "xiaomi-token-plan-ams": "mimo-v2.5-pro",
    "xiaomi-token-plan-sgp": "mimo-v2.5-pro",
}

Model = dict[str, Any]


class ScopedModel(TypedDict, total=False):
    model: Required[Model]
    thinkingLevel: ThinkingLevel | None


class ParsedModelResult(TypedDict, total=False):
    model: Model | None
    thinkingLevel: ThinkingLevel | None
    warning: str | None


class ResolveCliModelResult(TypedDict, total=False):
    model: Model | None
    thinkingLevel: ThinkingLevel | None
    warning: str | None
    error: str | None


class InitialModelResult(TypedDict, total=False):
    model: Model | None
    thinkingLevel: ThinkingLevel
    fallbackMessage: str | None


def _minimatch(text: str, pattern: str) -> bool:
    """``minimatch(text, pattern, {nocase: true})``."""
    return fnmatch.fnmatchcase(text.lower(), pattern.lower())


def is_alias(id: str) -> bool:
    """Whether a model id looks like an alias (no ``-YYYYMMDD`` date suffix)."""
    if id.endswith("-latest"):
        return True
    return re.search(r"-\d{8}$", id) is None


def find_exact_model_reference_match(
    model_reference: str, available_models: list[Model]
) -> Model | None:
    """Exact reference match: bare id or canonical ``provider/modelId``."""
    trimmed_reference = model_reference.strip()
    if not trimmed_reference:
        return None

    normalized_reference = trimmed_reference.lower()

    canonical_matches = [
        model
        for model in available_models
        if f"{model['provider']}/{model['id']}".lower() == normalized_reference
    ]
    if len(canonical_matches) == 1:
        return canonical_matches[0]
    if len(canonical_matches) > 1:
        return None

    slash_index = trimmed_reference.find("/")
    if slash_index != -1:
        provider = trimmed_reference[:slash_index].strip()
        model_id = trimmed_reference[slash_index + 1 :].strip()
        if provider and model_id:
            provider_matches = [
                model
                for model in available_models
                if model["provider"].lower() == provider.lower()
                and model["id"].lower() == model_id.lower()
            ]
            if len(provider_matches) == 1:
                return provider_matches[0]
            if len(provider_matches) > 1:
                return None

    id_matches = [
        model
        for model in available_models
        if model["id"].lower() == normalized_reference
    ]
    return id_matches[0] if len(id_matches) == 1 else None


def try_match_model(model_pattern: str, available_models: list[Model]) -> Model | None:
    """Try to match a pattern to a model from the available models list."""
    exact_match = find_exact_model_reference_match(model_pattern, available_models)
    if exact_match:
        return exact_match

    # No exact match - fall back to partial matching
    pattern = model_pattern.lower()
    matches = [
        model
        for model in available_models
        if pattern in model["id"].lower()
        or pattern in (model.get("name") or "").lower()
    ]

    if not matches:
        return None

    # Separate into aliases and dated versions
    aliases = [model for model in matches if is_alias(model["id"])]
    dated_versions = [model for model in matches if not is_alias(model["id"])]

    if aliases:
        # Prefer alias - if multiple aliases, pick the one that sorts highest
        aliases.sort(key=lambda model: model["id"].lower(), reverse=True)
        return aliases[0]

    # No alias found, pick latest dated version
    dated_versions.sort(key=lambda model: model["id"].lower(), reverse=True)
    return dated_versions[0]


def build_fallback_model(
    provider: str, model_id: str, available_models: list[Model]
) -> Model | None:
    provider_models = [
        model for model in available_models if model["provider"] == provider
    ]
    if not provider_models:
        return None

    default_id = default_model_per_provider.get(provider)
    if default_id:
        base_model = next(
            (model for model in provider_models if model["id"] == default_id),
            provider_models[0],
        )
    else:
        base_model = provider_models[0]

    return {**base_model, "id": model_id, "name": model_id}


def parse_model_pattern(
    pattern: str,
    available_models: list[Model],
    options: Mapping[str, Any] | None = None,
) -> ParsedModelResult:
    """Parse a pattern to extract model and thinking level.

    Handles models with colons in their IDs (e.g., OpenRouter's ``:exacto`` suffix).
    """
    # Try exact match first
    exact_match = try_match_model(pattern, available_models)
    if exact_match:
        return {"model": exact_match, "thinkingLevel": None, "warning": None}

    # No match - try splitting on last colon if present
    last_colon_index = pattern.rfind(":")
    if last_colon_index == -1:
        # No colons, pattern simply doesn't match any model
        return {"model": None, "thinkingLevel": None, "warning": None}

    prefix = pattern[:last_colon_index]
    suffix = pattern[last_colon_index + 1 :]

    if is_valid_thinking_level(suffix):
        # Valid thinking level - recurse on prefix and use this level
        result = parse_model_pattern(prefix, available_models, options)
        if result["model"]:
            # Only use this thinking level if no warning from inner recursion
            return {
                "model": result["model"],
                "thinkingLevel": None if result["warning"] else suffix,
                "warning": result["warning"],
            }
        return result

    # Invalid suffix
    allow_fallback = True
    if (
        options is not None
        and options.get("allowInvalidThinkingLevelFallback") is not None
    ):
        allow_fallback = bool(options["allowInvalidThinkingLevelFallback"])
    if not allow_fallback:
        # Strict mode (CLI --model parsing): treat it as part of the model id and fail.
        return {"model": None, "thinkingLevel": None, "warning": None}

    # Scope mode: recurse on prefix and warn
    result = parse_model_pattern(prefix, available_models, options)
    if result["model"]:
        return {
            "model": result["model"],
            "thinkingLevel": None,
            "warning": f'Invalid thinking level "{suffix}" in pattern "{pattern}". Using default instead.',
        }
    return result


async def resolve_model_scope(
    patterns: list[str], model_registry: Any
) -> list[ScopedModel]:
    """Resolve model patterns to actual Model objects with optional thinking levels."""
    available_models: list[Model] = await model_registry.get_available()
    scoped_models: list[ScopedModel] = []

    for pattern in patterns:
        # Check if pattern contains glob characters
        if "*" in pattern or "?" in pattern or "[" in pattern:
            # Extract optional thinking level suffix (e.g., "provider/*:high")
            colon_idx = pattern.rfind(":")
            glob_pattern = pattern
            thinking_level: ThinkingLevel | None = None

            if colon_idx != -1:
                suffix = pattern[colon_idx + 1 :]
                if is_valid_thinking_level(suffix):
                    thinking_level = suffix
                    glob_pattern = pattern[:colon_idx]

            # Match against "provider/modelId" format OR just model ID
            matching_models = [
                model
                for model in available_models
                if _minimatch(f"{model['provider']}/{model['id']}", glob_pattern)
                or _minimatch(model["id"], glob_pattern)
            ]

            if not matching_models:
                print(
                    chalk.yellow(f'Warning: No models match pattern "{pattern}"'),
                    file=sys.stderr,
                )
                continue

            for model in matching_models:
                if not any(
                    models_are_equal(scoped["model"], model) for scoped in scoped_models
                ):
                    scoped_models.append(
                        {"model": model, "thinkingLevel": thinking_level}
                    )
            continue

        result = parse_model_pattern(pattern, available_models)

        if result["warning"]:
            print(chalk.yellow(f"Warning: {result['warning']}"), file=sys.stderr)

        if not result["model"]:
            print(
                chalk.yellow(f'Warning: No models match pattern "{pattern}"'),
                file=sys.stderr,
            )
            continue

        # Avoid duplicates
        if not any(
            models_are_equal(scoped["model"], result["model"])
            for scoped in scoped_models
        ):
            scoped_models.append(
                {"model": result["model"], "thinkingLevel": result["thinkingLevel"]}
            )

    return scoped_models


def resolve_cli_model(options: Mapping[str, Any]) -> ResolveCliModelResult:
    """Resolve a single model from CLI flags."""
    cli_provider = options.get("cliProvider")
    cli_model = options.get("cliModel")
    cli_thinking = options.get("cliThinking")
    model_registry = options["modelRegistry"]

    if not cli_model:
        return {"model": None, "warning": None, "error": None}

    # Important: use *all* models here, not just models with pre-configured auth.
    available_models: list[Model] = model_registry.get_all()
    if not available_models:
        return {
            "model": None,
            "warning": None,
            "error": "No models available. Check your installation or add models to models.json.",
        }

    # Build canonical provider lookup (case-insensitive)
    provider_map: dict[str, str] = {}
    for model in available_models:
        provider_map[model["provider"].lower()] = model["provider"]

    provider = provider_map.get(cli_provider.lower()) if cli_provider else None
    if cli_provider and not provider:
        return {
            "model": None,
            "warning": None,
            "error": f'Unknown provider "{cli_provider}". Use --list-models to see available providers/models.',
        }

    # If no explicit --provider, try "provider/model" format first.
    pattern = cli_model
    inferred_provider = False

    if not provider:
        slash_index = cli_model.find("/")
        if slash_index != -1:
            maybe_provider = cli_model[:slash_index]
            canonical = provider_map.get(maybe_provider.lower())
            if canonical:
                provider = canonical
                pattern = cli_model[slash_index + 1 :]
                inferred_provider = True

    # If no provider was inferred from the slash, try exact matches without inference.
    if not provider:
        lower = cli_model.lower()
        exact = next(
            (
                model
                for model in available_models
                if model["id"].lower() == lower
                or f"{model['provider']}/{model['id']}".lower() == lower
            ),
            None,
        )
        if exact:
            return {
                "model": exact,
                "warning": None,
                "thinkingLevel": None,
                "error": None,
            }

    if cli_provider and provider:
        # Tolerate --model <provider>/<pattern> by stripping the provider prefix
        prefix = f"{provider}/"
        if cli_model.lower().startswith(prefix.lower()):
            pattern = cli_model[len(prefix) :]

    candidates = (
        [model for model in available_models if model["provider"] == provider]
        if provider
        else available_models
    )
    result = parse_model_pattern(
        pattern, candidates, {"allowInvalidThinkingLevelFallback": False}
    )
    model = result["model"]
    warning = result["warning"]
    thinking_level = result["thinkingLevel"]

    if model:
        # Prefer an authenticated exact raw id match when the provider was inferred.
        if inferred_provider:
            raw_exact_matches = [
                candidate
                for candidate in available_models
                if candidate["id"].lower() == cli_model.lower()
                and not models_are_equal(candidate, model)
            ]
            if raw_exact_matches and not model_registry.has_configured_auth(model):
                authenticated_raw_matches = [
                    candidate
                    for candidate in raw_exact_matches
                    if model_registry.has_configured_auth(candidate)
                ]
                if len(authenticated_raw_matches) == 1:
                    return {
                        "model": authenticated_raw_matches[0],
                        "thinkingLevel": None,
                        "warning": None,
                        "error": None,
                    }
        return {
            "model": model,
            "thinkingLevel": thinking_level,
            "warning": warning,
            "error": None,
        }

    # Fallback: match the full input as a raw model id across all models.
    if inferred_provider:
        lower = cli_model.lower()
        exact = next(
            (
                candidate
                for candidate in available_models
                if candidate["id"].lower() == lower
                or f"{candidate['provider']}/{candidate['id']}".lower() == lower
            ),
            None,
        )
        if exact:
            return {
                "model": exact,
                "warning": None,
                "thinkingLevel": None,
                "error": None,
            }

        # Also try parseModelPattern on the full input against all models
        fallback = parse_model_pattern(
            cli_model, available_models, {"allowInvalidThinkingLevelFallback": False}
        )
        if fallback["model"]:
            return {
                "model": fallback["model"],
                "thinkingLevel": fallback["thinkingLevel"],
                "warning": fallback["warning"],
                "error": None,
            }

    if provider:
        # Parse thinking level suffix before building the fallback model, but only
        # when --thinking is not explicitly provided.
        fallback_pattern = pattern
        fallback_thinking: ThinkingLevel | None = None
        if not cli_thinking:
            last_colon = pattern.rfind(":")
            if last_colon != -1:
                suffix = pattern[last_colon + 1 :]
                if is_valid_thinking_level(suffix):
                    fallback_pattern = pattern[:last_colon]
                    fallback_thinking = suffix

        fallback_model = build_fallback_model(
            provider, fallback_pattern, available_models
        )
        if fallback_model:
            requested_thinking = cli_thinking or fallback_thinking
            final_model = (
                {**fallback_model, "reasoning": True}
                if requested_thinking and requested_thinking != "off"
                else fallback_model
            )
            if warning:
                fallback_warning = (
                    f'{warning} Model "{fallback_pattern}" not found for provider "{provider}". '
                    "Using custom model id."
                )
            else:
                fallback_warning = f'Model "{fallback_pattern}" not found for provider "{provider}". Using custom model id.'
            return {
                "model": final_model,
                "thinkingLevel": fallback_thinking,
                "warning": fallback_warning,
                "error": None,
            }

    display = f"{provider}/{pattern}" if provider else cli_model
    return {
        "model": None,
        "thinkingLevel": None,
        "warning": warning,
        "error": f'Model "{display}" not found. Use --list-models to see available models.',
    }


async def find_initial_model(options: Mapping[str, Any]) -> InitialModelResult:
    """Find the initial model: CLI args, scoped models, saved default, first available."""
    cli_provider = options.get("cliProvider")
    cli_model = options.get("cliModel")
    scoped_models: list[ScopedModel] = options.get("scopedModels") or []
    is_continuing = bool(options.get("isContinuing"))
    default_provider = options.get("defaultProvider")
    default_model_id = options.get("defaultModelId")
    default_thinking_level = options.get("defaultThinkingLevel")
    model_registry = options["modelRegistry"]

    thinking_level: ThinkingLevel = DEFAULT_THINKING_LEVEL

    # 1. CLI args take priority
    if cli_provider and cli_model:
        resolved = resolve_cli_model(
            {
                "cliProvider": cli_provider,
                "cliModel": cli_model,
                "modelRegistry": model_registry,
            }
        )
        if resolved.get("error"):
            print(chalk.red(resolved["error"]), file=sys.stderr)
            raise SystemExit(1)
        if resolved.get("model"):
            return {
                "model": resolved["model"],
                "thinkingLevel": DEFAULT_THINKING_LEVEL,
                "fallbackMessage": None,
            }

    # 2. Use first model from scoped models (skip if continuing/resuming)
    if scoped_models and not is_continuing:
        return {
            "model": scoped_models[0]["model"],
            "thinkingLevel": scoped_models[0].get("thinkingLevel")
            or default_thinking_level
            or DEFAULT_THINKING_LEVEL,
            "fallbackMessage": None,
        }

    # 3. Try saved default from settings
    if default_provider and default_model_id:
        found = model_registry.find(default_provider, default_model_id)
        if found:
            if default_thinking_level:
                thinking_level = default_thinking_level
            return {
                "model": found,
                "thinkingLevel": thinking_level,
                "fallbackMessage": None,
            }

    # 4. Try first available model with valid API key
    available_models: list[Model] = await model_registry.get_available()

    if available_models:
        # Try to find a default model from known providers
        for provider, default_id in default_model_per_provider.items():
            match = next(
                (
                    model
                    for model in available_models
                    if model["provider"] == provider and model["id"] == default_id
                ),
                None,
            )
            if match:
                return {
                    "model": match,
                    "thinkingLevel": DEFAULT_THINKING_LEVEL,
                    "fallbackMessage": None,
                }

        # If no default found, use first available
        return {
            "model": available_models[0],
            "thinkingLevel": DEFAULT_THINKING_LEVEL,
            "fallbackMessage": None,
        }

    # 5. No model found
    return {
        "model": None,
        "thinkingLevel": DEFAULT_THINKING_LEVEL,
        "fallbackMessage": None,
    }

"""file search (``fd`` with a gitignore walk fallback)."""

import asyncio
import os
import re
import shutil
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from pathspec import GitIgnoreSpec

from .paths import to_display_path

# fd arguments fixed by the upstream implementation.
_FD_EXCLUDES: tuple[str, ...] = (
    "--exclude",
    ".git",
    "--exclude",
    ".git/*",
    "--exclude",
    ".git/**",
)


@runtime_checkable
class AbortSignal(Protocol):
    """Minimal ``AbortSignal`` surface; ``CancellationToken`` implements it."""

    @property
    def aborted(self) -> bool: ...

    def add_callback(self, callback: Callable[[], None]) -> None: ...

    def remove_callback(self, callback: Callable[[], None]) -> None: ...


@dataclass(frozen=True)
class FileEntry:
    """A search hit: display path plus whether it is a directory."""

    path: str
    is_directory: bool


def resolve_fd_path() -> str | None:
    """Locate the ``fd`` binary (or Debian's ``fdfind``), if installed."""
    return shutil.which("fd") or shutil.which("fdfind")


def build_fd_path_query(query: str) -> str:
    """Build fd's regex for a path query: literal segments joined by separators."""
    normalized = to_display_path(query)
    if "/" not in normalized:
        return normalized

    has_trailing_separator = normalized.endswith("/")
    trimmed = normalized.strip("/")
    if not trimmed:
        return normalized

    separator_pattern = r"[\\/]"
    segments = [_escape_regex(segment) for segment in trimmed.split("/") if segment]
    if not segments:
        return normalized

    pattern = separator_pattern.join(segments)
    if has_trailing_separator:
        pattern += separator_pattern
    return pattern


def _escape_regex(value: str) -> str:
    return re.sub(r"([.*+?^${}()|\[\]\\])", r"\\\1", value)


async def walk_directory_with_fd(
    base_dir: str,
    fd_path: str,
    query: str,
    max_results: int,
    signal: AbortSignal,
) -> list[FileEntry]:
    """Walk ``base_dir`` with ``fd``, honoring ``signal`` cancellation."""
    if signal.aborted:
        return []

    args = [
        "--base-directory",
        base_dir,
        "--max-results",
        str(max_results),
        "--type",
        "f",
        "--type",
        "d",
        "--follow",
        "--hidden",
        *_FD_EXCLUDES,
    ]
    if "/" in to_display_path(query):
        args.append("--full-path")
    if query:
        args.append(build_fd_path_query(query))

    try:
        process = await asyncio.create_subprocess_exec(
            fd_path,
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError:
        return []

    def on_abort() -> None:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()

    signal.add_callback(on_abort)
    # The token may have been aborted while the subprocess was starting.
    if signal.aborted:
        on_abort()

    try:
        stdout, _stderr = await process.communicate()
    finally:
        signal.remove_callback(on_abort)

    if signal.aborted or process.returncode != 0 or not stdout:
        return []

    results: list[FileEntry] = []
    for line in stdout.decode("utf-8", "replace").splitlines():
        if not line:
            continue
        display_line = to_display_path(line)
        has_trailing_separator = display_line.endswith("/")
        normalized_path = display_line[:-1] if has_trailing_separator else display_line
        if (
            normalized_path == ".git"
            or normalized_path.startswith(".git/")
            or "/.git/" in normalized_path
        ):
            continue
        results.append(
            FileEntry(path=display_line, is_directory=has_trailing_separator)
        )

    return results


def walk_directory(
    base_dir: str,
    query: str,
    max_results: int,
    signal: AbortSignal,
) -> list[FileEntry]:
    """Walk ``base_dir`` with ``os.scandir`` as a fallback for ``walk_directory_with_fd``.

    Emulates the fd flags the upstream uses: hidden entries included, ``.git``
    excluded, symlinks followed, and ``.gitignore`` files honored.
    """
    if signal.aborted:
        return []

    normalized_query = to_display_path(query)
    matcher = _build_matcher(normalized_query)
    results: list[FileEntry] = []
    visited: set[str] = set()

    # Depth-first stack of (directory, relative directory, inherited gitignore specs).
    stack: list[tuple[str, str, tuple[tuple[str, GitIgnoreSpec], ...]]] = [
        (base_dir, "", ())
    ]
    while stack and len(results) < max_results:
        if signal.aborted:
            break

        directory, relative_dir, parent_specs = stack.pop()
        real_path = os.path.realpath(directory)
        if real_path in visited:
            continue
        visited.add(real_path)

        specs = _read_gitignore(directory, relative_dir, parent_specs)

        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name)
        except OSError:
            continue

        child_directories: list[
            tuple[str, str, tuple[tuple[str, GitIgnoreSpec], ...]]
        ] = []
        for entry in entries:
            if signal.aborted:
                break

            full_path = os.path.join(directory, entry.name)
            if entry.is_symlink() and not os.path.exists(full_path):
                # Broken symlink: fd's --type f/--type d filters it out.
                continue

            try:
                is_directory = entry.is_dir()
            except OSError:
                is_directory = False

            if is_directory and entry.name == ".git":
                continue

            relative_path = (
                f"{relative_dir}/{entry.name}" if relative_dir else entry.name
            )
            if _is_ignored(specs, relative_path, is_directory):
                continue

            if matcher is None or matcher(relative_path, entry.name):
                results.append(
                    FileEntry(
                        path=to_display_path(relative_path)
                        + ("/" if is_directory else ""),
                        is_directory=is_directory,
                    )
                )
                if len(results) >= max_results:
                    break

            if is_directory:
                child_directories.append((full_path, relative_path, specs))

        # Reverse so the stack pops in alphabetical order.
        stack.extend(reversed(child_directories))

    return results


def _build_matcher(normalized_query: str) -> Callable[[str, str], bool] | None:
    if not normalized_query:
        return None

    # fd's smart case: a lowercase pattern is matched case-insensitively.
    flags = re.IGNORECASE if normalized_query == normalized_query.lower() else 0
    pattern = re.compile(build_fd_path_query(normalized_query), flags)
    full_path = "/" in normalized_query

    def matches(relative_path: str, name: str) -> bool:
        return (
            pattern.search(to_display_path(relative_path) if full_path else name)
            is not None
        )

    return matches


def _read_gitignore(
    directory: str,
    relative_dir: str,
    parent_specs: tuple[tuple[str, GitIgnoreSpec], ...],
) -> tuple[tuple[str, GitIgnoreSpec], ...]:
    gitignore_path = os.path.join(directory, ".gitignore")
    try:
        with open(gitignore_path, encoding="utf-8", errors="replace") as file:
            spec = GitIgnoreSpec.from_lines(file)
    except OSError:
        return parent_specs
    return (*parent_specs, (relative_dir, spec))


def _is_ignored(
    specs: tuple[tuple[str, GitIgnoreSpec], ...], relative_path: str, is_directory: bool
) -> bool:
    ignored = False
    for base, spec in specs:
        if base:
            if not relative_path.startswith(f"{base}/"):
                continue
            local_path = relative_path[len(base) + 1 :]
        else:
            local_path = relative_path
        if not local_path:
            continue

        target = f"{local_path}/" if is_directory else local_path
        for pattern in reversed(spec.patterns):
            if pattern.include is None:
                continue
            if pattern.match_file(target):
                ignored = pattern.include
                break
    return ignored

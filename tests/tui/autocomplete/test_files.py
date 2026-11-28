"""file-search cases (fd and the walk fallback)."""

import asyncio
import os
import shutil
from pathlib import Path

import pytest

from ui.tui.autocomplete import (
    CancellationToken,
    walk_directory,
    walk_directory_with_fd,
)
from ui.tui.autocomplete.files import build_fd_path_query, resolve_fd_path

FD_PATH = shutil.which("fd")


def run(coro):
    return asyncio.run(coro)


def setup_tree(
    base: Path, *, dirs: tuple[str, ...] = (), files: dict[str, str] | None = None
) -> None:
    for directory in dirs:
        (base / directory).mkdir(parents=True, exist_ok=True)
    for file_path, contents in (files or {}).items():
        target = base / file_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contents)


def paths(entries) -> list[str]:
    return [entry.path for entry in entries]


def test_build_fd_path_query_joins_segments_with_separators():
    assert build_fd_path_query("src") == "src"
    assert build_fd_path_query("tui/src") == r"tui[\\/]src"
    assert build_fd_path_query("src/") == r"src[\\/]"
    assert build_fd_path_query("a.b/c+d") == r"a\.b[\\/]c\+d"


def test_resolve_fd_path_returns_a_binary_or_none():
    fd_path = resolve_fd_path()
    assert fd_path is None or shutil.which(fd_path) is not None


@pytest.mark.skipif(FD_PATH is None, reason="fd is not installed")
class TestWalkDirectoryWithFd:
    def _entries(self, base: Path, query: str = "", max_results: int = 100, token=None):
        signal = token if token is not None else CancellationToken()
        return run(
            walk_directory_with_fd(str(base), str(FD_PATH), query, max_results, signal)
        )

    def test_returns_files_and_folders(self, tmp_path: Path):
        setup_tree(tmp_path, dirs=("src",), files={"README.md": "readme"})

        assert sorted(paths(self._entries(tmp_path))) == ["README.md", "src/"]

    def test_matches_query_case_insensitively(self, tmp_path: Path):
        setup_tree(tmp_path, dirs=("src",), files={"README.md": "readme"})

        assert paths(self._entries(tmp_path, "re")) == ["README.md"]

    def test_includes_hidden_paths_but_excludes_git(self, tmp_path: Path):
        setup_tree(
            tmp_path,
            dirs=(".seed", ".github", ".git"),
            files={
                ".seed/config.json": "{}",
                ".github/workflows/ci.yml": "name: ci",
                ".git/config": "[core]",
            },
        )

        found = paths(self._entries(tmp_path))
        assert ".seed/" in found
        assert ".github/" in found
        assert not any(path == ".git" or path.startswith(".git/") for path in found)

    def test_follows_symlinked_directories(self, tmp_path: Path):
        base = tmp_path / "cwd"
        outside = tmp_path / "outside"
        base.mkdir()
        outside.mkdir()
        setup_tree(base, files={"dir/some_file.txt": "real"})
        setup_tree(outside, files={"some_file.txt": "symlinked"})
        os.symlink(outside, base / "symlinked_dir")

        found = paths(self._entries(base, "some"))
        assert "dir/some_file.txt" in found
        assert "symlinked_dir/some_file.txt" in found

    def test_returns_symlinked_files(self, tmp_path: Path):
        setup_tree(tmp_path, files={"original.txt": "content"})
        os.symlink("original.txt", tmp_path / "link.txt")

        assert paths(self._entries(tmp_path, "link")) == ["link.txt"]

    def test_respects_max_results(self, tmp_path: Path):
        setup_tree(tmp_path, files={f"file{index}.txt": "x" for index in range(5)})

        assert len(self._entries(tmp_path, max_results=2)) == 2

    def test_cancelled_signal_returns_no_entries(self, tmp_path: Path):
        setup_tree(tmp_path, files={"file.txt": "x"})
        token = CancellationToken()
        token.cancel()

        assert self._entries(tmp_path, token=token) == []

    def test_missing_fd_binary_returns_no_entries(self, tmp_path: Path):
        setup_tree(tmp_path, files={"file.txt": "x"})

        entries = run(
            walk_directory_with_fd(
                str(tmp_path), "/nonexistent/fd", "", 10, CancellationToken()
            )
        )

        assert entries == []


class TestWalkDirectory:
    def _entries(self, base: Path, query: str = "", max_results: int = 100, token=None):
        signal = token if token is not None else CancellationToken()
        return walk_directory(str(base), query, max_results, signal)

    def test_lists_files_and_directories(self, tmp_path: Path):
        setup_tree(tmp_path, dirs=("src",), files={"README.md": "readme"})

        assert sorted(paths(self._entries(tmp_path))) == ["README.md", "src/"]

    def test_honors_gitignore_and_negation(self, tmp_path: Path):
        (tmp_path / ".gitignore").write_text(
            "*.log\n!keep.log\nblocked/\nnode_modules/\n"
        )
        setup_tree(
            tmp_path,
            dirs=("blocked", "node_modules/pkg", "sub"),
            files={
                "keep.py": "x",
                "ignored.log": "x",
                "keep.log": "x",
                "blocked/secret.py": "x",
                "node_modules/pkg/index.js": "x",
                "sub/.gitignore": "*.tmp\n",
                "sub/x.tmp": "x",
                "sub/y.py": "x",
            },
        )

        found = paths(self._entries(tmp_path))

        assert "keep.py" in found
        assert "keep.log" in found
        assert "sub/y.py" in found
        assert "ignored.log" not in found
        assert not any(path.startswith("blocked/") for path in found)
        assert not any(path.startswith("node_modules/") for path in found)
        assert "sub/x.tmp" not in found

    def test_includes_hidden_paths_but_excludes_git(self, tmp_path: Path):
        setup_tree(
            tmp_path,
            dirs=(".seed", ".git"),
            files={".seed/config.json": "{}", ".git/config": "[core]"},
        )

        found = paths(self._entries(tmp_path))
        assert ".seed/config.json" in found
        assert not any(path == ".git" or path.startswith(".git/") for path in found)

    def test_query_matches_basenames_case_insensitively(self, tmp_path: Path):
        setup_tree(tmp_path, files={"README.md": "x", "src.txt": "x"})

        assert paths(self._entries(tmp_path, "re")) == ["README.md"]

    def test_query_with_slash_matches_full_path(self, tmp_path: Path):
        setup_tree(
            tmp_path,
            files={
                "src/components/Button.tsx": "x",
                "src/utils/helpers.ts": "x",
            },
        )

        found = paths(self._entries(tmp_path, "components/"))
        assert found == ["src/components/Button.tsx"]

    def test_uppercase_query_is_case_sensitive(self, tmp_path: Path):
        setup_tree(tmp_path, files={"README.md": "x", "readme.md.bak": "x"})

        assert paths(self._entries(tmp_path, "README")) == ["README.md"]

    def test_follows_symlinked_directories_and_files(self, tmp_path: Path):
        base = tmp_path / "cwd"
        outside = tmp_path / "outside"
        base.mkdir()
        outside.mkdir()
        setup_tree(base, files={"dir/some_file.txt": "real", "original.txt": "content"})
        setup_tree(outside, files={"some_file.txt": "symlinked"})
        os.symlink(outside, base / "symlinked_dir")
        os.symlink("original.txt", base / "link.txt")

        found = paths(self._entries(base, "some"))
        assert "dir/some_file.txt" in found
        assert "symlinked_dir/some_file.txt" in found

        assert "link.txt" in paths(self._entries(base, "link.txt"))

    def test_does_not_recurse_into_symlink_cycles(self, tmp_path: Path):
        setup_tree(tmp_path, files={"dir/file.txt": "x"})
        os.symlink(tmp_path, tmp_path / "dir" / "loop")

        found = paths(self._entries(tmp_path, "file"))
        assert found == ["dir/file.txt"]

    def test_respects_max_results(self, tmp_path: Path):
        setup_tree(tmp_path, files={f"file{index}.txt": "x" for index in range(5)})

        assert len(self._entries(tmp_path, max_results=2)) == 2

    def test_cancelled_signal_returns_no_entries(self, tmp_path: Path):
        setup_tree(tmp_path, files={"file.txt": "x"})
        token = CancellationToken()
        token.cancel()

        assert self._entries(tmp_path, token=token) == []

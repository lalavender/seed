"""find 工具的执行测试。"""

import asyncio
from pathlib import Path

import pytest

from coding_agent.core.tools.find import create_find_tool


def _execute(tool, params):
    return asyncio.run(tool.execute("call-1", params))


def _text(result) -> str:
    return "\n".join(
        block.get("text", "")
        for block in result["content"]
        if block.get("type") == "text"
    )


def _custom_operations(files: list[str], path_exists: bool = True):
    async def exists(_path: str) -> bool:
        return path_exists

    async def glob(_pattern: str, _cwd: str, _options: dict) -> list[str]:
        return files

    return {"exists": exists, "glob": glob}


def test_find_relativizes_results_and_marks_directories(tmp_path: Path) -> None:
    files = [
        str(tmp_path / "src" / "main.py"),
        str(tmp_path / "src" / "pkg") + "/",
    ]

    result = _execute(
        create_find_tool(str(tmp_path), {"operations": _custom_operations(files)}),
        {"pattern": "*"},
    )

    text = _text(result)
    assert "src/main.py" in text
    assert "src/pkg/" in text
    assert result["details"] is None


def test_find_reports_no_results(tmp_path: Path) -> None:
    result = _execute(
        create_find_tool(str(tmp_path), {"operations": _custom_operations([])}),
        {"pattern": "*.py"},
    )

    assert _text(result) == "No files found matching pattern"
    assert result["details"] is None


def test_find_reports_missing_path(tmp_path: Path) -> None:
    tool = create_find_tool(
        str(tmp_path),
        {"operations": _custom_operations([], path_exists=False)},
    )

    with pytest.raises(RuntimeError, match="Path not found"):
        _execute(tool, {"pattern": "*.py"})


def test_find_reports_result_limit(tmp_path: Path) -> None:
    files = [str(tmp_path / "a.py"), str(tmp_path / "b.py")]

    result = _execute(
        create_find_tool(str(tmp_path), {"operations": _custom_operations(files)}),
        {"pattern": "*.py", "limit": 2},
    )

    assert result["details"]["resultLimitReached"] == 2
    assert "2 results limit reached. Use limit=4 for more" in _text(result)


def test_path_pattern_is_relative_to_search_directory() -> None:
    from coding_agent.core.tools.find import prepare_fd_pattern

    prepared = prepare_fd_pattern("src/*.ts", "/repo")

    assert prepared["pattern"] == "/repo/src/*.ts"
    assert prepared["fullPath"] is True
    assert prepared["ignoreCase"] is True


def test_basename_pattern_stays_unprefixed() -> None:
    from coding_agent.core.tools.find import prepare_fd_pattern

    prepared = prepare_fd_pattern("*.ts", "/repo")

    assert prepared["pattern"] == "*.ts"
    assert prepared["fullPath"] is False


def test_leading_dot_slash_is_ignored() -> None:
    from coding_agent.core.tools.find import prepare_fd_pattern

    prepared = prepare_fd_pattern("./src/*.ts", "/repo")

    assert prepared["pattern"] == "/repo/src/*.ts"


def test_search_root_glob_characters_are_escaped() -> None:
    from coding_agent.core.tools.find import prepare_fd_pattern

    prepared = prepare_fd_pattern("src/*.ts", "/tmp/a[b]")

    assert prepared["pattern"] == "/tmp/a\\[b\\]/src/*.ts"

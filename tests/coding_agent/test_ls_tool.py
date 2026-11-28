"""ls 工具的执行测试。"""

import asyncio
from pathlib import Path

import pytest

from coding_agent.core.tools.ls import create_ls_tool


def _execute(tool, params):
    return asyncio.run(tool.execute("call-1", params))


def _text(result) -> str:
    return "\n".join(
        block.get("text", "")
        for block in result["content"]
        if block.get("type") == "text"
    )


def test_ls_sorts_entries_and_marks_directories(tmp_path: Path) -> None:
    (tmp_path / "beta").mkdir()
    (tmp_path / "Alpha").mkdir()
    (tmp_path / "z.txt").write_text("", encoding="utf-8")
    (tmp_path / ".hidden").write_text("", encoding="utf-8")

    text = _text(_execute(create_ls_tool(str(tmp_path)), {"path": "."}))

    assert text.split("\n") == [".hidden", "Alpha/", "beta/", "z.txt"]


def test_ls_reports_entry_limit(tmp_path: Path) -> None:
    for name in ("a.txt", "b.txt", "c.txt"):
        (tmp_path / name).write_text("", encoding="utf-8")

    result = _execute(create_ls_tool(str(tmp_path)), {"path": ".", "limit": 2})

    text = _text(result)
    assert text.startswith("a.txt\nb.txt")
    assert "2 entries limit reached. Use limit=4 for more" in text
    assert result["details"]["entryLimitReached"] == 2


def test_ls_reports_empty_directory(tmp_path: Path) -> None:
    result = _execute(create_ls_tool(str(tmp_path)), {"path": "."})

    assert _text(result) == "(empty directory)"
    assert result["details"] is None


def test_ls_reports_not_a_directory(tmp_path: Path) -> None:
    target = tmp_path / "file.txt"
    target.write_text("", encoding="utf-8")

    with pytest.raises(RuntimeError, match="Not a directory"):
        _execute(create_ls_tool(str(tmp_path)), {"path": "file.txt"})


def test_ls_reports_missing_path(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="Path not found"):
        _execute(create_ls_tool(str(tmp_path)), {"path": "missing"})

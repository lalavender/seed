"""grep 工具的执行测试。"""

import asyncio
from pathlib import Path

import pytest

from coding_agent.core.tools.grep import create_grep_tool
from coding_agent.utils.tools_manager import get_tool_path

pytestmark = pytest.mark.skipif(get_tool_path("rg") is None, reason="ripgrep 不可用")


def _execute(tool, params):
    return asyncio.run(tool.execute("call-1", params))


def _text(result) -> str:
    return "\n".join(
        block.get("text", "")
        for block in result["content"]
        if block.get("type") == "text"
    )


def test_grep_finds_matches_across_files(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("alpha\nbeta\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("beta gamma\n", encoding="utf-8")

    text = _text(_execute(create_grep_tool(str(tmp_path)), {"pattern": "beta"}))

    assert "a.txt:2: beta" in text
    assert "b.py:1: beta gamma" in text


def test_grep_honors_glob_and_ignore_case(tmp_path: Path) -> None:
    (tmp_path / "upper.txt").write_text("HELLO\n", encoding="utf-8")
    (tmp_path / "lower.py").write_text("hello\n", encoding="utf-8")

    text = _text(
        _execute(
            create_grep_tool(str(tmp_path)),
            {"pattern": "hello", "glob": "*.py", "ignoreCase": True},
        )
    )

    assert "lower.py:1: hello" in text
    assert "upper.txt" not in text


def test_grep_includes_context_lines(tmp_path: Path) -> None:
    target = tmp_path / "target.txt"
    target.write_text("before\nmatch\nafter\n", encoding="utf-8")

    text = _text(
        _execute(
            create_grep_tool(str(tmp_path)),
            {"pattern": "match", "context": 1},
        )
    )

    assert "target.txt-1- before" in text
    assert "target.txt:2: match" in text
    assert "target.txt-3- after" in text


def test_grep_reports_no_matches(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("alpha\n", encoding="utf-8")

    result = _execute(create_grep_tool(str(tmp_path)), {"pattern": "zzz"})

    assert _text(result) == "No matches found"
    assert result["details"] is None


def test_grep_stops_at_limit(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hit\nhit\nhit\n", encoding="utf-8")

    result = _execute(
        create_grep_tool(str(tmp_path)),
        {"pattern": "hit", "limit": 2},
    )

    assert result["details"]["matchLimitReached"] == 2
    assert "2 matches limit reached" in _text(result)


def test_grep_ignores_ripgreprc(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "target.txt").write_text("abc123\n", encoding="utf-8")
    config = tmp_path / "ripgreprc"
    config.write_text("--fixed-strings\n", encoding="utf-8")
    monkeypatch.setenv("RIPGREP_CONFIG_PATH", str(config))

    text = _text(_execute(create_grep_tool(str(tmp_path)), {"pattern": "abc\\d+"}))

    assert "abc123" in text

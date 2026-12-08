"""edit 工具的参数预处理与执行测试。"""

import asyncio
import json
from pathlib import Path

import pytest

from agent.agent_loop import prepare_tool_call_arguments
from ai.utils.validation import validate_tool_arguments
from coding_agent.core.tools.edit import create_edit_tool


def _execute(tool, params):
    return asyncio.run(tool.execute("call-1", params))


def test_prepare_and_execute_edit(tmp_path: Path) -> None:
    tool = create_edit_tool(str(tmp_path))
    target = tmp_path / "sample.txt"
    target.write_text("one\ntwo\n", encoding="utf-8")

    # 模型可能把 edits 作为 JSON 字符串发送，prepareArguments 必须先把它解析成数组。
    tool_call = {
        "name": "edit",
        "arguments": {
            "path": "sample.txt",
            "edits": json.dumps([{"oldText": "two", "newText": "TWO"}]),
        },
    }
    prepared = prepare_tool_call_arguments(tool, tool_call)
    assert prepared["arguments"]["edits"] == [{"oldText": "two", "newText": "TWO"}]

    validated = validate_tool_arguments(
        {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        },
        prepared,
    )
    result = _execute(tool, validated)

    assert result["content"][0]["text"] == (
        "Successfully replaced 1 block(s) in sample.txt."
    )
    assert "TWO" in target.read_text(encoding="utf-8")


def test_prepare_legacy_old_text_fields(tmp_path: Path) -> None:
    tool = create_edit_tool(str(tmp_path))

    prepared = prepare_tool_call_arguments(
        tool,
        {
            "name": "edit",
            "arguments": {"path": "sample.txt", "oldText": "a", "newText": "b"},
        },
    )

    assert prepared["arguments"] == {
        "path": "sample.txt",
        "edits": [{"oldText": "a", "newText": "b"}],
    }


def test_edit_applies_multiple_disjoint_edits(tmp_path: Path) -> None:
    target = tmp_path / "sample.txt"
    target.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")

    result = _execute(
        create_edit_tool(str(tmp_path)),
        {
            "path": "sample.txt",
            "edits": [
                {"oldText": "alpha", "newText": "ALPHA"},
                {"oldText": "gamma", "newText": "GAMMA"},
            ],
        },
    )

    assert result["content"][0]["text"] == (
        "Successfully replaced 2 block(s) in sample.txt."
    )
    assert target.read_text(encoding="utf-8") == "ALPHA\nbeta\nGAMMA\n"


def test_edit_reports_missing_text(tmp_path: Path) -> None:
    target = tmp_path / "sample.txt"
    target.write_text("one\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="Could not find the exact text"):
        _execute(
            create_edit_tool(str(tmp_path)),
            {
                "path": "sample.txt",
                "edits": [{"oldText": "missing", "newText": "new"}],
            },
        )


def test_edit_rejects_duplicate_text(tmp_path: Path) -> None:
    target = tmp_path / "sample.txt"
    target.write_text("same\nsame\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="Found 2 occurrences"):
        _execute(
            create_edit_tool(str(tmp_path)),
            {"path": "sample.txt", "edits": [{"oldText": "same", "newText": "new"}]},
        )


def test_edit_preserves_mixed_line_endings(tmp_path: Path) -> None:
    target = tmp_path / "mixed.txt"
    target.write_bytes(b"a\r\nb\nc\r\n")

    _execute(
        create_edit_tool(str(tmp_path)),
        {"path": "mixed.txt", "edits": [{"oldText": "b", "newText": "B"}]},
    )

    assert target.read_bytes() == b"a\r\nB\nc\r\n"


def test_edit_preserves_crlf_for_replaced_and_new_lines(tmp_path: Path) -> None:
    target = tmp_path / "crlf.txt"
    target.write_bytes(b"a\r\nb\r\n")

    _execute(
        create_edit_tool(str(tmp_path)),
        {"path": "crlf.txt", "edits": [{"oldText": "b", "newText": "B1\nB2"}]},
    )

    assert target.read_bytes() == b"a\r\nB1\r\nB2\r\n"

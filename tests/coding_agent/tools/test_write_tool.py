"""write 工具的执行测试。"""

import asyncio
from pathlib import Path

import pytest

from coding_agent.core.tools.write import create_write_tool


def _execute(tool, params, signal=None):
    return asyncio.run(tool.execute("call-1", params, signal))


def _text(result) -> str:
    return "\n".join(
        block.get("text", "")
        for block in result["content"]
        if block.get("type") == "text"
    )


def test_write_creates_parent_directories(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "dir" / "file.txt"

    result = _execute(
        create_write_tool(str(tmp_path)),
        {"path": "nested/dir/file.txt", "content": "hello"},
    )

    assert target.read_text(encoding="utf-8") == "hello"
    assert _text(result) == "Successfully wrote 5 bytes to nested/dir/file.txt"


def test_write_overwrites_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "file.txt"
    target.write_text("old", encoding="utf-8")

    _execute(create_write_tool(str(tmp_path)), {"path": "file.txt", "content": "new"})

    assert target.read_text(encoding="utf-8") == "new"


def test_write_aborted_signal_does_not_write(tmp_path: Path) -> None:
    class AbortSignal:
        aborted = True

    target = tmp_path / "file.txt"

    with pytest.raises(RuntimeError, match="Operation aborted"):
        _execute(
            create_write_tool(str(tmp_path)),
            {"path": "file.txt", "content": "data"},
            AbortSignal(),
        )

    assert not target.exists()

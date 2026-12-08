"""read 工具的执行测试。"""

import asyncio
import base64
from pathlib import Path

import pytest

from coding_agent.core.tools.read import (
    DEFAULT_MAX_BYTES,
    create_read_tool,
)


def _execute(tool, params):
    return asyncio.run(tool.execute("call-1", params))


def _text(result) -> str:
    return "\n".join(
        block.get("text", "")
        for block in result["content"]
        if block.get("type") == "text"
    )


def test_read_offset_and_limit(tmp_path: Path) -> None:
    target = tmp_path / "lines.txt"
    target.write_text("one\ntwo\nthree\nfour\nfive\n", encoding="utf-8")

    result = _execute(
        create_read_tool(str(tmp_path)),
        {"path": "lines.txt", "offset": 2, "limit": 2},
    )

    text = _text(result)
    assert "two" in text
    assert "three" in text
    assert "Use offset=4 to continue." in text
    assert result["details"] is None


def test_read_offset_beyond_end(tmp_path: Path) -> None:
    target = tmp_path / "lines.txt"
    target.write_text("one\ntwo\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="Offset 10 is beyond end of file"):
        _execute(create_read_tool(str(tmp_path)), {"path": "lines.txt", "offset": 10})


def test_read_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        _execute(create_read_tool(str(tmp_path)), {"path": "missing.txt"})


def test_read_first_line_exceeding_byte_limit(tmp_path: Path) -> None:
    target = tmp_path / "long.txt"
    target.write_text("x" * (DEFAULT_MAX_BYTES + 1), encoding="utf-8")

    result = _execute(create_read_tool(str(tmp_path)), {"path": "long.txt"})

    assert "exceeds" in _text(result)
    truncation = result["details"]["truncation"]
    assert truncation["firstLineExceedsLimit"] is True


def test_read_image_returns_attachment(tmp_path: Path) -> None:
    async def access(_path: str) -> None:
        return None

    async def read_file(_path: str) -> bytes:
        return b"fake-image"

    async def detect_image_mime_type(_path: str) -> str:
        return "image/png"

    tool = create_read_tool(
        str(tmp_path),
        {
            "autoResizeImages": False,
            "operations": {
                "access": access,
                "readFile": read_file,
                "detectImageMimeType": detect_image_mime_type,
            },
        },
    )

    result = _execute(tool, {"path": "image.png"})

    assert result["content"][0]["text"] == "Read image file [image/png]"
    image = result["content"][1]
    assert image["type"] == "image"
    assert image["mimeType"] == "image/png"
    assert image["data"] == base64.b64encode(b"fake-image").decode("ascii")


def test_read_empty_file_returns_empty_line(tmp_path: Path) -> None:
    target = tmp_path / "empty.txt"
    target.write_text("", encoding="utf-8")

    result = _execute(create_read_tool(str(tmp_path)), {"path": "empty.txt"})

    assert _text(result) == ""


def test_read_empty_file_with_offset_returns_empty_line(tmp_path: Path) -> None:
    target = tmp_path / "empty.txt"
    target.write_text("", encoding="utf-8")

    result = _execute(
        create_read_tool(str(tmp_path)), {"path": "empty.txt", "offset": 1}
    )

    assert _text(result) == ""


def test_read_streams_offset_window_and_reports_total(tmp_path: Path) -> None:
    target = tmp_path / "lines.txt"
    target.write_text("".join(f"{i}\n" for i in range(10)), encoding="utf-8")

    result = _execute(
        create_read_tool(str(tmp_path)),
        {"path": "lines.txt", "offset": 3, "limit": 2},
    )

    text = _text(result)
    assert "2\n3" in text
    assert "7 more lines in file" in text
    assert "4\n5" not in text

"""把工具输出整理成文本：收集子进程字节流、裁掉尾部空行。"""

from typing import Any


async def read_stream_text(stream: Any) -> str:
    """逐块读取字节流并解码为文本，直到 EOF。"""
    chunks: list[bytes] = []
    while True:
        chunk = await stream.read(64 * 1024)
        if not chunk:
            return b"".join(chunks).decode("utf-8", "replace")
        chunks.append(chunk)


def trim_trailing_empty_lines(lines: list[str]) -> list[str]:
    """去掉行尾的空行。"""
    end = len(lines)
    while end > 0 and lines[end - 1] == "":
        end -= 1
    return lines[:end]

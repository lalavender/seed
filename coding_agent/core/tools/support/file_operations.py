"""工具可插拔操作共用的默认文件操作实现。"""

import asyncio
import os
from pathlib import Path


async def read_file_bytes(absolute_path: str) -> bytes:
    """在线程中读取文件原始字节。"""
    return await asyncio.to_thread(Path(absolute_path).read_bytes)


async def write_file_text(absolute_path: str, content: str) -> None:
    """在线程中写入文本，保留 ``newline=""`` 以免改写换行符。"""
    await asyncio.to_thread(
        Path(absolute_path).write_text, content, encoding="utf-8", newline=""
    )


async def access_path(absolute_path: str, mode: int) -> None:
    """检查路径存在且具备 ``mode`` 所需的访问权限。"""
    # 文件缺失时由 os.stat 抛出带 errno 的 FileNotFoundError
    os.stat(absolute_path)
    if not os.access(absolute_path, mode):
        raise PermissionError(13, "EACCES: permission denied", absolute_path)


def read_line_window(
    absolute_path: str, start_line: int, limit: int | None
) -> dict[str, object]:
    """按行流式读取窗口，返回窗口内容与文件总行数。

    行号语义与 ``content.split("\\n")`` 一致：文件以换行结尾时，末尾空行也计数。
    只保留请求的行，文件其余部分只做计数，不占用内存。
    """
    lines: list[str] = []
    total = 0
    ends_with_newline = False
    with open(absolute_path, "rb") as file:
        for raw in file:
            ends_with_newline = raw.endswith(b"\n")
            if total >= start_line and (limit is None or len(lines) < limit):
                text = raw.decode("utf-8", "replace")
                lines.append(text[:-1] if text.endswith("\n") else text)
            total += 1
    if ends_with_newline:
        if total >= start_line and (limit is None or len(lines) < limit):
            lines.append("")
        total += 1
    if total == 0:
        total = 1
        if start_line == 0 and (limit is None or limit > 0):
            lines = [""]
    return {"lines": lines, "totalLines": total}

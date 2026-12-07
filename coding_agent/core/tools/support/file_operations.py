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

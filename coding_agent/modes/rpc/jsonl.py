"""JSONL 序列化与 LF 行读取。"""

import asyncio
import codecs
import json
import threading
from collections.abc import AsyncIterator, Callable
from typing import Any

#: 单次读取的字节数；只影响延迟与内存，不影响分帧。
_READ_CHUNK = 65536


def serialize_json_line(value: Any) -> str:
    """序列化一条严格 JSONL 记录（仅用 LF 分帧）。"""
    return f"{json.dumps(value, ensure_ascii=False, separators=(',', ':'))}\n"


async def read_jsonl_lines(stream: asyncio.StreamReader) -> AsyncIterator[str]:
    """按 LF 分帧读取 JSONL 记录，供异步子进程使用。

    分帧规则与 :func:`attach_jsonl_line_reader` 一致：只按 ``\\n`` 拆分（不把
    U+2028 / U+2029 当行分隔符）、去掉行尾 ``\\r``、末尾无换行的残行照常产出。
    增量解码 UTF-8，避免多字节字符被读取块边界截断。非法字节替换成 U+FFFD
    而不抛异常：一个坏字节不该带走整条流（上游 ``StringDecoder`` 行为相同）。
    """
    # 用 read() 而不是 readline()：后者对超过 64KB 的单行抛 LimitOverrunError，
    # 而 RPC 行可能很长（图片、大段消息）。
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    buffer = ""

    def emit(text: str) -> str:
        return text[:-1] if text.endswith("\r") else text

    while True:
        chunk = await stream.read(_READ_CHUNK)
        buffer += decoder.decode(chunk, final=not chunk)
        while (newline_index := buffer.find("\n")) != -1:
            yield emit(buffer[:newline_index])
            buffer = buffer[newline_index + 1 :]
        if not chunk:
            break
    if buffer:
        yield emit(buffer)


def attach_jsonl_line_reader(
    stream: Any, on_line: Callable[[str], None]
) -> Callable[[], None]:
    """给行来源附加只按 LF 分帧的 JSONL 读取器。

    流需提供 ``readline()``（文本流）或 ``read()``；记录只按 ``\n`` 拆分，
    与源码一致，避免 readline 额外识别其它 Unicode 行分隔符。
    """
    closed = False

    def emit_line(line: str) -> None:
        on_line(line.removesuffix("\r"))

    if hasattr(stream, "readline"):

        def read_loop() -> None:
            while not closed:
                line = stream.readline()
                if not line:
                    break
                if line.endswith("\n"):
                    emit_line(line[:-1])
                else:
                    emit_line(line)

        thread = threading.Thread(
            target=read_loop, daemon=True, name="seed-jsonl-reader"
        )
        thread.start()

        def detach() -> None:
            nonlocal closed
            closed = True

        return detach

    buffer = ""

    def feed(chunk: str) -> None:
        nonlocal buffer
        buffer += chunk
        while True:
            newline_index = buffer.find("\n")
            if newline_index == -1:
                return
            emit_line(buffer[:newline_index])
            buffer = buffer[newline_index + 1 :]

    def end() -> None:
        nonlocal buffer
        if buffer:
            emit_line(buffer)
            buffer = ""

    def detach() -> None:
        nonlocal closed
        closed = True

    for chunk in iter(lambda: stream.read(65536), ""):
        if closed:
            break
        feed(chunk)
    end()
    return detach

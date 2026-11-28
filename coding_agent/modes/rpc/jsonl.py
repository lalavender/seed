"""JSONL 序列化与 LF 行读取。"""

import json
import threading
from collections.abc import Callable
from typing import Any


def serialize_json_line(value: Any) -> str:
    """序列化一条严格 JSONL 记录（仅用 LF 分帧）。"""
    return f"{json.dumps(value, ensure_ascii=False, separators=(',', ':'))}\n"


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

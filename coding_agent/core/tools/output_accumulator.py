"""流式输出累积器，限制内存并落盘完整输出。"""

import codecs
import os
import tempfile
from typing import IO, Any, TypedDict

from agent.harness.utils.truncate import utf8_byte_length

from .support.truncate import (
    DEFAULT_MAX_BYTES,
    DEFAULT_MAX_LINES,
    TruncationResult,
    truncate_tail,
)


class OutputAccumulatorOptions(TypedDict, total=False):
    """累积器的上限与临时文件前缀。"""

    maxLines: int
    maxBytes: int
    tempFilePrefix: str


class OutputSnapshot(TypedDict, total=False):
    """某一时刻的输出快照。"""

    content: str
    truncation: TruncationResult
    fullOutputPath: str


def default_temp_file_path(prefix: str) -> str:
    """生成随机临时文件名。"""
    file_id = os.urandom(8).hex()
    return os.path.join(tempfile.gettempdir(), f"{prefix}-{file_id}.log")


def byte_length(text: str) -> int:
    """返回文本的 UTF-8 字节长度。"""
    return utf8_byte_length(text)


class OutputAccumulator:
    """增量累积流式输出，并保持内存占用有界。"""

    def __init__(self, options: OutputAccumulatorOptions | None = None) -> None:
        options = options or {}
        self.maxLines = options.get("maxLines", DEFAULT_MAX_LINES)
        self.max_bytes = options.get("maxBytes", DEFAULT_MAX_BYTES)
        self.maxRollingBytes = max(self.max_bytes * 2, 1)
        self.tempFilePrefix = options.get("tempFilePrefix", "seed-output")
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

        self.rawChunks: list[bytes] = []
        self.tailText = ""
        self.tailBytes = 0
        self.tailStartsAtLineBoundary = True
        self.totalRawBytes = 0
        self.totalDecodedBytes = 0
        self.completedLines = 0
        self.totalLines = 0
        self.currentLineBytes = 0
        self.hasOpenLine = False
        self.finished = False

        self.tempFilePath: str | None = None
        self.tempFileStream: IO[bytes] | None = None

    def append(self, data: bytes) -> None:
        """追加一块原始字节，并同步更新解码文本与行计数。"""
        if self.finished:
            raise RuntimeError("Cannot append to a finished output accumulator")

        self.totalRawBytes += len(data)
        self.append_decoded_text(self.decoder.decode(data, False))

        if self.tempFileStream or self.should_use_temp_file():
            self.ensure_temp_file()
            if self.tempFileStream is not None:
                self.tempFileStream.write(data)
        elif len(data) > 0:
            self.rawChunks.append(data)

    def finish(self) -> None:
        """结束输入，刷新解码器并确保需要时已落盘。"""
        if self.finished:
            return
        self.finished = True
        self.append_decoded_text(self.decoder.decode(b"", True))
        if self.should_use_temp_file():
            self.ensure_temp_file()

    def snapshot(self, options: dict[str, Any] | None = None) -> OutputSnapshot:
        """返回当前文本、截断信息与完整输出路径。"""
        options = options or {}
        tail_truncation = truncate_tail(
            self.get_snapshot_text(),
            {"maxLines": self.maxLines, "maxBytes": self.max_bytes},
        )
        truncated = (
            self.totalLines > self.maxLines or self.totalDecodedBytes > self.max_bytes
        )
        truncated_by = (
            tail_truncation.get("truncatedBy")
            or ("bytes" if self.totalDecodedBytes > self.max_bytes else "lines")
            if truncated
            else None
        )
        truncation = TruncationResult(**tail_truncation)
        truncation["truncated"] = truncated
        truncation["truncatedBy"] = truncated_by
        truncation["totalLines"] = self.totalLines
        truncation["totalBytes"] = self.totalDecodedBytes
        truncation["maxLines"] = self.maxLines
        truncation["maxBytes"] = self.max_bytes

        if options.get("persistIfTruncated") and truncation["truncated"]:
            self.ensure_temp_file()

        snapshot = OutputSnapshot(
            content=truncation["content"],
            truncation=truncation,
        )
        if self.tempFilePath is not None:
            snapshot["fullOutputPath"] = self.tempFilePath
        return snapshot

    async def close_temp_file(self) -> None:
        """关闭临时文件句柄。"""
        if not self.tempFileStream:
            return

        stream = self.tempFileStream
        self.tempFileStream = None
        try:
            stream.flush()
        finally:
            stream.close()

    def get_last_line_bytes(self) -> int:
        """返回当前未结束行的字节数。"""
        return self.currentLineBytes

    def append_decoded_text(self, text: str) -> None:
        """更新解码文本、滚动窗口与行统计。"""
        if len(text) == 0:
            return

        bytes_ = byte_length(text)
        self.totalDecodedBytes += bytes_
        self.tailText += text
        self.tailBytes += bytes_
        if self.tailBytes > self.maxRollingBytes * 2:
            self.trim_tail()

        newlines = text.count("\n")
        if newlines == 0:
            self.currentLineBytes += bytes_
            self.hasOpenLine = True
        else:
            last_newline = text.rfind("\n")
            self.completedLines += newlines
            tail = text[last_newline + 1 :]
            self.currentLineBytes = byte_length(tail)
            self.hasOpenLine = len(tail) > 0
        self.totalLines = self.completedLines + (1 if self.hasOpenLine else 0)

    def trim_tail(self) -> None:
        """把滚动文本裁剪到上限，并按 UTF-8 边界对齐。"""
        buffer = _encode_utf8(self.tailText)
        if len(buffer) <= self.maxRollingBytes:
            self.tailBytes = len(buffer)
            return

        start = len(buffer) - self.maxRollingBytes
        while start < len(buffer) and (buffer[start] & 0xC0) == 0x80:
            start += 1

        if start != 0:
            self.tailStartsAtLineBoundary = buffer[start - 1] == 0x0A
        self.tailText = buffer[start:].decode("utf-8", "replace")
        self.tailBytes = byte_length(self.tailText)

    def get_snapshot_text(self) -> str:
        """返回从完整行开始的滚动文本。"""
        if self.tailStartsAtLineBoundary:
            return self.tailText

        first_newline = self.tailText.find("\n")
        return (
            self.tailText if first_newline == -1 else self.tailText[first_newline + 1 :]
        )

    def should_use_temp_file(self) -> bool:
        """是否已超过任一截断上限。"""
        return (
            self.totalRawBytes > self.max_bytes
            or self.totalDecodedBytes > self.max_bytes
            or self.totalLines > self.maxLines
        )

    def ensure_temp_file(self) -> None:
        """创建临时文件并写入此前缓存的原始块。"""
        if self.tempFilePath:
            return
        self.tempFilePath = default_temp_file_path(self.tempFilePrefix)
        descriptor = os.open(
            self.tempFilePath, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
        )
        self.tempFileStream = os.fdopen(descriptor, "wb")  # noqa: SIM115 - close_temp_file 负责关闭
        for chunk in self.rawChunks:
            self.tempFileStream.write(chunk)
        self.rawChunks = []


def _encode_utf8(text: str) -> bytes:
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-8", "surrogatepass")

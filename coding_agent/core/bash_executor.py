"""Bash execution with streaming output.

Deviation: the temp-file stream is a plain buffered binary file (the port has no
``WriteStream``); it is flushed and closed where the source ends the stream.
"""

import codecs
import os
import tempfile
from typing import Any, TypedDict

from ..utils.ansi import strip_ansi
from ..utils.shell import sanitize_binary_output
from .tools.bash import BashOperations
from .tools.truncate import DEFAULT_MAX_BYTES, truncate_tail


class BashExecutorOptions(TypedDict, total=False):
    """Options for the bash executor."""

    onChunk: Any  # callback for streaming output chunks (already sanitized)
    signal: Any  # AbortSignal for cancellation


class BashResult(TypedDict, total=False):
    """Result of a bash execution."""

    output: str
    exitCode: int | None
    cancelled: bool
    truncated: bool
    fullOutputPath: str | None


def _utf16_len(text: str) -> int:
    """JavaScript ``string.length`` (UTF-16 code units)."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


async def execute_bash_with_operations(
    command: str,
    cwd: str,
    operations: BashOperations,
    options: BashExecutorOptions | None = None,
) -> BashResult:
    """Execute a bash command using custom ``BashOperations`` (remote execution)."""
    options = options or {}
    output_chunks: list[str] = []
    max_output_bytes = DEFAULT_MAX_BYTES * 2
    state: dict[str, Any] = {
        "outputBytes": 0,
        "totalBytes": 0,
        "tempFilePath": None,
        "tempFileStream": None,
    }

    def ensure_temp_file() -> None:
        if state["tempFilePath"]:
            return
        file_id = os.urandom(8).hex()
        state["tempFilePath"] = os.path.join(
            tempfile.gettempdir(), f"seed-bash-{file_id}.log"
        )
        state["tempFileStream"] = open(state["tempFilePath"], "wb")  # noqa: SIM115 - closed below
        for chunk in output_chunks:
            state["tempFileStream"].write(chunk.encode("utf-8", "replace"))

    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def on_data(data: bytes) -> None:
        state["totalBytes"] += len(data)

        # Sanitize: strip ANSI, replace binary garbage, normalize newlines
        text = sanitize_binary_output(strip_ansi(decoder.decode(data, False))).replace(
            "\r", ""
        )

        # Start writing to temp file if exceeds threshold
        if state["totalBytes"] > DEFAULT_MAX_BYTES:
            ensure_temp_file()

        if state["tempFileStream"] is not None:
            state["tempFileStream"].write(text.encode("utf-8", "replace"))

        # Keep rolling buffer
        output_chunks.append(text)
        state["outputBytes"] += _utf16_len(text)
        while state["outputBytes"] > max_output_bytes and len(output_chunks) > 1:
            removed = output_chunks.pop(0)
            state["outputBytes"] -= _utf16_len(removed)

        # Stream to callback
        if options.get("onChunk"):
            options["onChunk"](text)

    def close_temp_file() -> None:
        if state["tempFileStream"] is not None:
            state["tempFileStream"].close()
            state["tempFileStream"] = None

    signal = options.get("signal")
    try:
        result = await operations["exec"](
            command,
            cwd,
            {"onData": on_data, "signal": signal},
        )

        text = "".join(output_chunks)
        truncation_result = truncate_tail(text)
        if truncation_result.get("truncated"):
            ensure_temp_file()
        close_temp_file()
        cancelled = (
            bool(getattr(signal, "aborted", False)) if signal is not None else False
        )

        return BashResult(
            output=(truncation_result.get("content") or "")
            if truncation_result.get("truncated")
            else text,
            exitCode=None if cancelled else result.get("exitCode"),
            cancelled=cancelled,
            truncated=truncation_result.get("truncated", False),
            fullOutputPath=state["tempFilePath"],
        )
    except Exception:
        # Check if it was an abort
        if signal is not None and getattr(signal, "aborted", False):
            text = "".join(output_chunks)
            truncation_result = truncate_tail(text)
            if truncation_result.get("truncated"):
                ensure_temp_file()
            close_temp_file()
            return BashResult(
                output=(truncation_result.get("content") or "")
                if truncation_result.get("truncated")
                else text,
                exitCode=None,
                cancelled=True,
                truncated=truncation_result.get("truncated", False),
                fullOutputPath=state["tempFilePath"],
            )

        close_temp_file()
        raise

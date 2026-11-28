"""带截断的 shell 捕获。"""

from collections.abc import Awaitable, Callable
from typing import Any, TypedDict

from ..types import ExecutionEnv, ExecutionError, Result, err, ok, to_error
from .truncate import DEFAULT_MAX_BYTES, truncate_tail, utf8_byte_length, utf16_len


class ShellCaptureOptions(TypedDict, total=False):
    """去掉 ``onStdout``/``onStderr`` 并加上 ``onChunk`` 的 ``ShellExecOptions``。"""

    cwd: str
    env: dict[str, str]
    timeout: float
    abortSignal: Any
    onChunk: Callable[[str], None]


class ShellCaptureResult(TypedDict, total=False):
    output: str
    exitCode: int | None
    cancelled: bool
    truncated: bool
    fullOutputPath: str


def to_execution_error(error: Any) -> ExecutionError:
    """把异常规整为 ExecutionError。"""
    if isinstance(error, ExecutionError):
        return error
    cause = to_error(error)
    return ExecutionError("unknown", str(cause), cause)


def sanitize_binary_output(str: str) -> str:
    """移除控制字符与不可打印码点。"""
    return "".join(char for char in str if _is_printable_code_point(ord(char)))


def _is_printable_code_point(code: int) -> bool:
    if code in (0x09, 0x0A, 0x0D):
        return True
    if code <= 0x1F:
        return False
    return not 0xFFF9 <= code <= 0xFFFB


async def execute_shell_with_capture(
    env: ExecutionEnv,
    command: str,
    options: ShellCaptureOptions | None = None,
) -> Result:
    """执行 shell 命令，把净化后的输出流式送入截断处理。"""
    options = options or {}
    output_chunks: list[str] = []
    output_bytes = 0
    max_output_bytes = DEFAULT_MAX_BYTES * 2

    total_bytes = 0
    full_output_path: str | None = None
    full_output_chunks: list[str] = []
    capture_error: ExecutionError | None = None

    write_ops: list[Callable[[], Awaitable[Result]]] = []

    def reserve_full_output(initial_content: str) -> None:
        nonlocal full_output_path
        if full_output_path is not None or capture_error is not None:
            return
        # 移植版在内存中收集完整输出，等 ``exec`` 返回后再持久化：
        # 捕获循环使用的同步 stdout/stderr 回调里没法 await 异步的 FileSystem。
        full_output_chunks.append(initial_content)
        full_output_path = ""  # 标记：文件还需要被创建

    def append_full_output(text: str) -> None:
        if full_output_path is None or capture_error is not None:
            return
        if full_output_path == "":
            full_output_chunks.append(text)
            return
        path = full_output_path

        async def _append() -> Result:
            append_result = await env.append_file(
                path, text, options.get("abortSignal")
            )
            return (
                ok(None)
                if append_result["ok"] is True
                else err(to_execution_error(append_result["error"]))
            )

        write_ops.append(_append)

    def ensure_full_output_file(initial_content: str) -> None:
        reserve_full_output(initial_content)

    def on_chunk(chunk: str) -> None:
        nonlocal total_bytes, output_bytes, capture_error
        try:
            total_bytes += utf8_byte_length(chunk)
            text = sanitize_binary_output(chunk).replace("\r", "")
            if total_bytes > DEFAULT_MAX_BYTES and full_output_path is None:
                ensure_full_output_file("".join(output_chunks) + text)
            else:
                append_full_output(text)
            output_chunks.append(text)
            output_bytes += utf16_len(text)
            while output_bytes > max_output_bytes and len(output_chunks) > 1:
                removed = output_chunks.pop(0)
                output_bytes -= utf16_len(removed)
            on_chunk_callback = options.get("onChunk")
            if on_chunk_callback is not None:
                on_chunk_callback(text)
        except Exception as error:  # noqa: BLE001 - 回调异常编码为捕获错误
            capture_error = to_execution_error(error)

    exec_options = {key: value for key, value in options.items() if key != "onChunk"}
    exec_options["onStdout"] = on_chunk
    exec_options["onStderr"] = on_chunk

    try:
        result = await env.exec(command, exec_options)
        tail_output = "".join(output_chunks)
        truncation_result = truncate_tail(tail_output)
        if truncation_result["truncated"] and full_output_path is None:
            ensure_full_output_file(tail_output)

        if full_output_path == "":
            # 现在又可以 await 了，把缓冲的完整输出持久化。
            content = "".join(full_output_chunks)
            temp_file = await env.create_temp_file(
                {
                    "prefix": "bash-",
                    "suffix": ".log",
                    "abortSignal": options.get("abortSignal"),
                }
            )
            if temp_file["ok"] is not True:
                return err(to_execution_error(temp_file["error"]))
            full_output_path = temp_file["value"]
            append_result = await env.append_file(
                full_output_path, content, options.get("abortSignal")
            )
            if append_result["ok"] is not True:
                return err(to_execution_error(append_result["error"]))

        for op in write_ops:
            write_result = await op()
            if write_result["ok"] is not True:
                return err(write_result["error"])

        if capture_error is not None:
            return err(capture_error)

        if result["ok"] is not True:
            abort_signal = options.get("abortSignal")
            if result["error"]["code"] == "aborted" or (
                abort_signal is not None and abort_signal.aborted
            ):
                return ok(
                    {
                        "output": truncation_result["content"]
                        if truncation_result["truncated"]
                        else tail_output,
                        "exitCode": None,
                        "cancelled": True,
                        "truncated": truncation_result["truncated"],
                        "fullOutputPath": full_output_path or None,
                    }
                )
            return err(result["error"])

        abort_signal = options.get("abortSignal")
        cancelled = bool(abort_signal is not None and abort_signal.aborted)
        return ok(
            {
                "output": truncation_result["content"]
                if truncation_result["truncated"]
                else tail_output,
                "exitCode": None if cancelled else result["value"]["exitCode"],
                "cancelled": cancelled,
                "truncated": truncation_result["truncated"],
                "fullOutputPath": full_output_path or None,
            }
        )
    except Exception as error:  # noqa: BLE001 - 统一编码为执行错误
        return err(to_execution_error(error))

"""Keep the TUI's stdout clean.

This module monkey-patches :data:`sys.stdout`: writes to the hijacked stream are
forwarded to stderr, and :func:`writeRawStdout` still writes to the real stdout.
"""

import asyncio
import errno
import os
import sys
from typing import Any, TextIO

RAW_STDOUT_RETRY_DELAY_MS = 10
_RETRYABLE_ERRNOS = (errno.ENOBUFS, errno.EAGAIN, errno.EWOULDBLOCK)


class _StdoutPage:
    """Lightweight stdout stand-in whose attribute access never recurses."""

    _redirected: bool = False

    def write(self, text: str) -> int:
        return _raw_stderr_write(text)

    def flush(self) -> None:
        return None

    def writelines(self, lines: Any) -> None:
        for line in lines:
            self.write(line)

    def isatty(self) -> bool:
        return False

    def __getattr__(self, name: str) -> Any:
        return getattr(_raw_stderr_stream(), name)


class StdoutTakeoverState:
    def __init__(
        self,
        raw_stdout_write: Any,
        raw_stderr_write: Any,
        original_stdout_write: TextIO,
    ) -> None:
        self.raw_stdout_write = raw_stdout_write
        self.raw_stderr_write = raw_stderr_write
        self.original_stdout_write = original_stdout_write


stdout_takeover_state: StdoutTakeoverState | None = None
_original_stdout: TextIO = sys.stdout
_pending_writes: list[asyncio.Task[None]] = []


def _raw_stderr_stream() -> TextIO:
    return (
        stdout_takeover_state.raw_stderr_write if stdout_takeover_state else sys.stderr
    )


def _raw_stderr_write(text: str) -> int:
    return _raw_stderr_stream().write(text)


def get_raw_stdout_write() -> Any:
    if stdout_takeover_state:
        return stdout_takeover_state.raw_stdout_write
    return sys.stdout.write


async def write_raw_stdout_chunk(text: str) -> None:
    while True:
        try:
            write = get_raw_stdout_write()
            write(text)
            stream = (
                stdout_takeover_state.original_stdout_write
                if stdout_takeover_state
                else sys.stdout
            )
            stream.flush()
            return
        except OSError as error:
            if error.errno not in _RETRYABLE_ERRNOS:
                raise
            await asyncio.sleep(RAW_STDOUT_RETRY_DELAY_MS / 1000)
        except ValueError:  # closed stream: not retryable
            raise


def take_over_stdout() -> None:
    global stdout_takeover_state
    if stdout_takeover_state:
        return

    raw_stdout_write = sys.stdout.write
    raw_stderr_write = sys.stderr
    original_stdout_write = sys.stdout

    page = _StdoutPage()
    sys.stdout = page  # type: ignore[assignment]

    stdout_takeover_state = StdoutTakeoverState(
        raw_stdout_write, raw_stderr_write, original_stdout_write
    )


def restore_stdout() -> None:
    global stdout_takeover_state
    if not stdout_takeover_state:
        return

    sys.stdout = stdout_takeover_state.original_stdout_write
    stdout_takeover_state = None


def is_stdout_taken_over() -> bool:
    return stdout_takeover_state is not None


def _write_failure(error: BaseException) -> None:
    print(f"Failed to write to stdout: {error}", file=sys.stderr)
    os._exit(1)


def write_raw_stdout(text: str) -> None:
    if len(text) == 0:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # No event loop: write synchronously (the port has no promise queue).
        try:
            get_raw_stdout_write()(text)
            (
                stdout_takeover_state.original_stdout_write
                if stdout_takeover_state
                else sys.stdout
            ).flush()
        except OSError as error:
            _write_failure(error)
        return
    task = loop.create_task(write_raw_stdout_chunk(text))
    _pending_writes.append(task)
    task.add_done_callback(_collect_write)


def _collect_write(task: asyncio.Task[None]) -> None:
    if task in _pending_writes:
        _pending_writes.remove(task)
    if not task.cancelled() and task.exception() is not None:
        _write_failure(task.exception() or RuntimeError("stdout write failed"))


async def wait_for_raw_stdout_backpressure() -> None:
    while True:
        # 只等待未完成的写任务：asyncio 3.14 的 gather 在全部 future 已完成时
        # 同步返回、不让出事件循环。已完成但尚未被 done 回调回收的任务会让
        # 循环永远拿不到调度机会，主线程 100% CPU 空转。
        pending = [task for task in _pending_writes if not task.done()]
        if not pending:
            return
        await asyncio.gather(*pending, return_exceptions=True)


async def flush_raw_stdout() -> None:
    await wait_for_raw_stdout_backpressure()
    await write_raw_stdout_chunk("")

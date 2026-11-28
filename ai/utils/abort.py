"""包装异步操作的 abort signal 辅助函数。"""

import asyncio
from collections.abc import Awaitable
from contextlib import suppress
from typing import Any

from .abort_signal import AbortController, AbortError, AbortSignal


def abort_reason(signal: AbortSignal) -> BaseException:
    if signal.reason is not None:
        return (
            signal.reason
            if isinstance(signal.reason, BaseException)
            else AbortError(str(signal.reason))
        )
    return AbortError()


def operation_signal(signal: AbortSignal | None = None) -> AbortSignal:
    """Create an operation-local signal for public APIs whose signal is optional."""
    return signal if signal is not None else AbortController().signal


async def race_with_abort_signal[T](operation: Awaitable[T], signal: AbortSignal) -> T:
    """Stop waiting for an operation when its signal aborts.

    The abandoned awaitable keeps running and its result is observed, so a later
    failure is always handled.
    """
    if signal.aborted:
        _observe(operation)
        raise abort_reason(signal)

    task = asyncio.ensure_future(operation)
    loop = asyncio.get_running_loop()
    aborted = loop.create_future()

    def on_abort() -> None:
        if not aborted.done():
            aborted.set_result(None)

    signal.add_event_listener("abort", on_abort, once=True)
    try:
        done, _pending = await asyncio.wait(
            {task, aborted}, return_when=asyncio.FIRST_COMPLETED
        )
        if task in done:
            return task.result()
        # Aborted while waiting: keep observing the abandoned task.
        task.add_done_callback(lambda future: future.cancelled() or future.exception())
        raise abort_reason(signal)
    finally:
        signal.remove_event_listener("abort", on_abort)


def _observe(operation: Awaitable[Any]) -> None:
    async def _drain() -> None:
        # 有意忽略其结果。
        with suppress(Exception):
            await operation

    task = asyncio.ensure_future(_drain())
    task.add_done_callback(lambda future: future.cancelled() or future.exception())

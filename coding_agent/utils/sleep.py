"""可中止的异步 sleep。"""

import asyncio

from agent.abort import AbortSignal


async def sleep(ms: int, signal: AbortSignal | None = None) -> None:
    """等待 ``ms`` 毫秒；信号中止时抛出 ``RuntimeError("Aborted")``。"""
    if signal is not None and signal.aborted:
        raise RuntimeError("Aborted")
    if ms <= 0:
        return

    loop = asyncio.get_running_loop()
    aborted = asyncio.Event()

    def on_abort() -> None:
        loop.call_soon_threadsafe(aborted.set)

    if signal is not None:
        signal.add_event_listener("abort", on_abort)
    try:
        try:
            await asyncio.wait_for(aborted.wait(), ms / 1000)
        except TimeoutError:
            return
        raise RuntimeError("Aborted")
    finally:
        if signal is not None:
            signal.remove_event_listener("abort", on_abort)

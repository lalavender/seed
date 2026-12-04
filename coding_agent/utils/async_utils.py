"""异步等待辅助。"""

import asyncio
from collections.abc import Coroutine

from agent.abort import AbortSignal


def start_background(coro: Coroutine[object, object, object]) -> None:
    """在后台运行协程：有事件循环时创建 task，否则用 ``asyncio.run`` 执行。"""
    try:
        asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        asyncio.run(coro)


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

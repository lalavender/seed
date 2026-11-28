"""可中止的 sleep。"""

import asyncio

from .abort import race_with_abort_signal
from .abort_signal import AbortSignal


async def sleep(ms: float, signal: AbortSignal) -> None:
    signal.throw_if_aborted()
    await race_with_abort_signal(asyncio.sleep(ms / 1000), signal)

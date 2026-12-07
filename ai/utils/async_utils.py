"""时间、异步等待与回调辅助."""

import asyncio
import time
from collections.abc import Awaitable
from datetime import UTC, datetime
from typing import Any

from .abort import AbortSignal, race_with_abort_signal


def now_ms() -> int:
    """当前 UTC 毫秒时间戳."""
    return time.time_ns() // 1_000_000


def iso_now() -> str:
    """毫秒固定三位、以 ``Z`` 结尾的 UTC 时间."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


async def maybe_await(value: Any) -> Any:
    """返回值可能是 awaitable 时统一等待它."""
    return await value if isinstance(value, Awaitable) else value


async def sleep(ms: float, signal: AbortSignal) -> None:
    signal.throw_if_aborted()
    await race_with_abort_signal(asyncio.sleep(ms / 1000), signal)

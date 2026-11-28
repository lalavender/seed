"""工具实现共享的异步与中止辅助函数。"""

import inspect
from typing import Any

from agent.abort import AbortSignal


async def await_maybe(value: object) -> Any:
    """值可等待时等待它；同步操作直接返回原值。"""
    if inspect.isawaitable(value):
        return await value
    return value


def check_aborted(signal: AbortSignal | None) -> None:
    """信号已中止时抛出 ``RuntimeError("Operation aborted")``。"""
    if signal is not None and signal.aborted:
        raise RuntimeError("Operation aborted")

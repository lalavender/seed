"""同步返回流、异步执行 setup 的桥。

``stream``/``stream_simple`` 契约要求同步返回 ``AssistantMessageEventStream``，
而 auth 解析、provider 查找等是异步的：先返回外层流，把 setup 放到后台任务；
成功则转发内层事件，失败则把异常编码为 ``error`` 事件结束流。
"""

import asyncio
import time
from collections.abc import AsyncIterable, Awaitable, Callable
from typing import Any

from ...types import Api, AssistantMessage, AssistantMessageEvent, Model
from ...utils.event_stream import AssistantMessageEventStream


def _create_setup_error_message(
    model: Model[Api],
    error: BaseException,
    timestamp: int,
    stop_reason: str,
) -> AssistantMessage:
    return {
        "role": "assistant",
        "content": [],
        "api": model["api"],
        "provider": model["provider"],
        "model": model["id"],
        "usage": {
            "input": 0,
            "output": 0,
            "cacheRead": 0,
            "cacheWrite": 0,
            "totalTokens": 0,
            "cost": {
                "input": 0,
                "output": 0,
                "cacheRead": 0,
                "cacheWrite": 0,
                "total": 0,
            },
        },
        "stopReason": "aborted" if stop_reason == "aborted" else "error",
        "errorMessage": str(error),
        "timestamp": timestamp,
    }


def _has_result(source: Any) -> bool:
    return callable(getattr(source, "result", None))


async def _forward_stream(
    target: AssistantMessageEventStream,
    source: AsyncIterable[AssistantMessageEvent],
) -> None:
    result: AssistantMessage | None = None
    async for event in source:
        target.push(event)
        if event["type"] == "done":
            result = event["message"]
        elif event["type"] == "error":
            result = event["error"]
    if _has_result(source):
        result = await source.result()  # type: ignore[attr-defined]
    target.end(result)


def lazy_stream(
    model: Model[Api],
    setup: Callable[[], Awaitable[AsyncIterable[AssistantMessageEvent]]],
    signal: Any = None,
) -> AssistantMessageEventStream:
    """立即返回流，``setup()`` 在后台执行；失败以 ``error`` 事件结束。"""
    started_at = int(time.time() * 1000)
    outer = AssistantMessageEventStream()

    async def run() -> None:
        try:
            inner = await setup()
            await _forward_stream(outer, inner)
        except Exception as error:  # noqa: BLE001 - 终止错误编码进流，与实现模块的契约一致
            aborted = signal is not None and signal.aborted
            message = _create_setup_error_message(
                model, error, started_at, "aborted" if aborted else "error"
            )
            event: AssistantMessageEvent = {
                "type": "error",
                "reason": "aborted" if aborted else "error",
                "error": message,
            }
            outer.push(event)
            outer.end(message)

    asyncio.get_running_loop().create_task(run())
    return outer

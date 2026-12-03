"""assistant 事件流实现。"""

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from typing import Any, cast

from ..types import AssistantMessage, AssistantMessageEvent

_UNSET = object()


class EventStream[T, R = T]:
    """通用事件流：生产者推送事件，消费者迭代它们。

    ``R`` 是 :meth:`result` 交付的最终结果。
    """

    def __init__(
        self, is_complete: Callable[[T], bool], extract_result: Callable[[T], R]
    ) -> None:
        self._queue: deque[T] = deque()
        self._waiting: deque[asyncio.Future[T | None]] = deque()
        self._is_complete = is_complete
        self._extract_result = extract_result
        self._final: Any = _UNSET
        self._final_future: asyncio.Future[R] | None = None
        self.done = False

    # -- 生产者侧 ----------------------------------------------------------

    def push(self, event: T) -> None:
        if self.done:
            return

        if self._is_complete(event):
            self.done = True
            self._resolve_final(self._extract_result(event))

        # 交付给等待的消费者或入队。
        waiter = self._waiting.popleft() if self._waiting else None
        if waiter is not None and not waiter.done():
            waiter.set_result(event)
        else:
            self._queue.append(event)

    def end(self, result: R | None = None) -> None:
        self.done = True
        if result is not None:
            self._resolve_final(result)
        # 通知所有等待的消费者流已结束。
        while self._waiting:
            waiter = self._waiting.popleft()
            if not waiter.done():
                waiter.set_result(None)

    # -- 消费者侧 ----------------------------------------------------------

    async def __aiter__(self) -> AsyncIterator[T]:
        while True:
            if len(self._queue) > 0:
                value = self._queue.popleft()
                yield value
            elif self.done:
                return
            else:
                waiter: asyncio.Future[T | None] = (
                    asyncio.get_running_loop().create_future()
                )
                self._waiting.append(waiter)
                value = await waiter
                if value is None:
                    return
                yield value

    async def result(self) -> R:
        if self._final is not _UNSET:
            return cast("R", self._final)
        if self._final_future is None:
            self._final_future = asyncio.get_running_loop().create_future()
        return await self._final_future

    # -- 辅助函数 ----------------------------------------------------------

    def _resolve_final(self, result: R) -> None:
        self._final = result
        if self._final_future is not None and not self._final_future.done():
            self._final_future.set_result(result)


class AssistantMessageEventStream(EventStream[AssistantMessageEvent, AssistantMessage]):
    """一次 assistant 响应的事件流；它也记录响应耗时。

    最终消息（``done``/``error`` 事件，或传给 :meth:`end` 的结果）会获得 ``durationMs``，从流创建开始用单调时钟测量，除非消息已有该字段或其 ``timestamp`` 早于流创建时间。
    """

    def __init__(self) -> None:
        super().__init__(
            lambda event: event["type"] == "done" or event["type"] == "error",
            _extract_final_message,
        )
        self._started_at = int(time.time() * 1000)
        self._started_at_monotonic = time.monotonic()

    def push(self, event: AssistantMessageEvent) -> None:
        if event["type"] == "done":
            self._time(event["message"])
        elif event["type"] == "error":
            self._time(event["error"])
        super().push(event)

    def end(self, result: AssistantMessage | None = None) -> None:
        if result is not None:
            self._time(result)
        super().end(result)

    def _time(self, message: AssistantMessage) -> None:
        if (
            self.done
            or message.get("durationMs") is not None
            or message["timestamp"] < self._started_at
        ):
            return
        message["durationMs"] = max(
            0, round((time.monotonic() - self._started_at_monotonic) * 1000)
        )


def _extract_final_message(event: AssistantMessageEvent) -> AssistantMessage:
    if event["type"] == "done":
        return event["message"]
    if event["type"] == "error":
        return event["error"]
    raise ValueError("Unexpected event type for final result")


def create_assistant_message_event_stream() -> AssistantMessageEventStream:
    """AssistantMessageEventStream 的工厂函数（供扩展使用）。"""
    return AssistantMessageEventStream()

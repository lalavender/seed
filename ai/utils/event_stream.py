"""assistant 事件流实现。"""

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from typing import Any, cast

from ..types import AssistantMessage, AssistantMessageEvent

_UNSET = object()


class _FifoQueue[T]:
    """Queue that enqueues on the left and dequeues on the right (TS ``FifoQueue``)."""

    __slots__ = ("_incoming", "_outgoing")

    def __init__(self) -> None:
        self._incoming: list[T] = []
        self._outgoing: list[T] = []

    def __len__(self) -> int:
        return len(self._incoming) + len(self._outgoing)

    def enqueue(self, value: T) -> None:
        self._incoming.append(value)

    def dequeue(self) -> T | None:
        if not self._outgoing:
            while self._incoming:
                self._outgoing.append(self._incoming.pop())
        return self._outgoing.pop() if self._outgoing else None


class EventStream[T, R = T]:
    """Generic event stream: producers push events, consumers iterate them.

    ``R`` is the final result delivered by :meth:`result`.
    """

    def __init__(
        self, is_complete: Callable[[T], bool], extract_result: Callable[[T], R]
    ) -> None:
        self._queue: _FifoQueue[T] = _FifoQueue()
        self._waiting: deque[asyncio.Future[T | None]] = deque()
        self._is_complete = is_complete
        self._extract_result = extract_result
        self._final: Any = _UNSET
        self._final_future: asyncio.Future[R] | None = None
        self.done = False

    # -- producer side ------------------------------------------------------

    def push(self, event: T) -> None:
        if self.done:
            return

        if self._is_complete(event):
            self.done = True
            self._resolve_final(self._extract_result(event))

        # Deliver to a waiting consumer or queue it.
        waiter = self._waiting.popleft() if self._waiting else None
        if waiter is not None and not waiter.done():
            waiter.set_result(event)
        else:
            self._queue.enqueue(event)

    def end(self, result: R | None = None) -> None:
        self.done = True
        if result is not None:
            self._resolve_final(result)
        # Notify all waiting consumers that the stream ended.
        while self._waiting:
            waiter = self._waiting.popleft()
            if not waiter.done():
                waiter.set_result(None)

    # -- consumer side ------------------------------------------------------

    async def __aiter__(self) -> AsyncIterator[T]:
        while True:
            if len(self._queue) > 0:
                value = self._queue.dequeue()
                if value is None:
                    continue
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

    # -- helpers ------------------------------------------------------------

    def _resolve_final(self, result: R) -> None:
        self._final = result
        if self._final_future is not None and not self._final_future.done():
            self._final_future.set_result(result)


class AssistantMessageEventStream(EventStream[AssistantMessageEvent, AssistantMessage]):
    """Event stream of one assistant response; it also times the response.

    The final message (``done``/``error`` event, or the result passed to
    :meth:`end`) gets ``durationMs``, measured with a monotonic clock from the
    stream's creation, unless the message already has one or its ``timestamp``
    predates the stream.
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
    """Factory function for AssistantMessageEventStream (for use in extensions)."""
    return AssistantMessageEventStream()

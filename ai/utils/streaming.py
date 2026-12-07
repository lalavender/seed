"""assistant 事件流、惰性流桥与输出骨架."""

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable
from typing import Any, cast

from ..types import Api, AssistantMessage, AssistantMessageEvent, Model, empty_usage
from .async_utils import now_ms

_UNSET = object()


class EventStream[T, R = T]:
    """通用事件流：生产者推送事件，消费者迭代它们.

    ``R`` 是 :meth:`result` 交付的最终结果。
    """

    def __init__(
        self, is_complete: Callable[[T], bool], extract_result: Callable[[T], R]
    ) -> None:
        """建立空的事件队列与等待者队列."""
        self._queue: deque[T] = deque()
        self._waiting: deque[asyncio.Future[T | None]] = deque()
        self._is_complete = is_complete
        self._extract_result = extract_result
        self._final: Any = _UNSET
        self._final_future: asyncio.Future[R] | None = None
        self.done = False

    # -- 生产者侧 ----------------------------------------------------------

    def push(self, event: T) -> None:
        """推入事件并记录其时间，供耗时统计."""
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
        """结束流并按需记录最终结果的时间."""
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
        """按入队顺序产出事件直到流结束."""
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
        """等待并返回最终结果；未提供结果时立即失败而不是永久挂起."""
        if self._final is not _UNSET:
            return cast("R", self._final)
        if self.done:
            # 生产者结束流但没有提供最终结果：等待会永久挂起。
            raise RuntimeError("Stream ended without a result")
        if self._final_future is None:
            self._final_future = asyncio.get_running_loop().create_future()
        return await self._final_future

    # -- 辅助函数 ----------------------------------------------------------

    def _resolve_final(self, result: R) -> None:
        """记录最终结果并唤醒等待者."""
        self._final = result
        if self._final_future is not None and not self._final_future.done():
            self._final_future.set_result(result)


class AssistantMessageEventStream(EventStream[AssistantMessageEvent, AssistantMessage]):
    """一次 assistant 响应的事件流；它也记录响应耗时.

    最终消息（``done``/``error`` 事件，或传给 :meth:`end` 的结果）会获得 ``durationMs``，从流创建开始用单调时钟测量，除非消息已有该字段或其 ``timestamp`` 早于流创建时间。
    """

    def __init__(self) -> None:
        """建立按 done 或 error 判定终止的消息流."""
        super().__init__(
            lambda event: event["type"] == "done" or event["type"] == "error",
            _extract_final_message,
        )
        self._started_at = int(time.time() * 1000)
        self._started_at_monotonic = time.monotonic()

    def push(self, event: AssistantMessageEvent) -> None:
        """推入事件并记录其时间，供耗时统计."""
        if event["type"] == "done":
            self._time(event["message"])
        elif event["type"] == "error":
            self._time(event["error"])
        super().push(event)

    def end(self, result: AssistantMessage | None = None) -> None:
        """结束流并按需记录最终结果的时间."""
        if result is not None:
            self._time(result)
        super().end(result)

    def _time(self, message: AssistantMessage) -> None:
        """记录消息的耗时；已记录或是早于开流时间的消息则跳过."""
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
    """从终止事件里取出最终消息."""
    if event["type"] == "done":
        return event["message"]
    if event["type"] == "error":
        return event["error"]
    raise ValueError("Unexpected event type for final result")


def create_assistant_message_event_stream() -> AssistantMessageEventStream:
    """AssistantMessageEventStream 的工厂函数（供扩展使用）."""
    return AssistantMessageEventStream()


def create_assistant_output(model: Model[Any], api: Api) -> AssistantMessage:
    """带零 usage 和 ``pending`` 状态的 assistant 消息."""
    return {
        "role": "assistant",
        "content": [],
        "api": api,
        "provider": model["provider"],
        "model": model["id"],
        "usage": empty_usage(),
        "stopReason": "pending",
        "timestamp": now_ms(),
    }


def create_assistant_output_dict(model: Model[Any], api: Api) -> dict[str, Any]:
    """与 :func:`create_assistant_output` 相同的可变字典视图.

    适配器在流式过程中会追加协议特定的中间字段，因此需要未收窄的映射。
    """
    return cast("dict[str, Any]", create_assistant_output(model, api))


def _create_setup_error_message(
    model: Model[Api],
    error: BaseException,
    timestamp: int,
    stop_reason: str,
) -> AssistantMessage:
    """构造初始化失败时的错误消息，把异常编码进流."""
    output = create_assistant_output(model, model["api"])
    output["stopReason"] = "aborted" if stop_reason == "aborted" else "error"
    output["errorMessage"] = str(error)
    output["timestamp"] = timestamp
    return output


async def _forward_stream(
    target: AssistantMessageEventStream,
    source: AsyncIterable[AssistantMessageEvent],
) -> None:
    """把一个流的事件转发到另一个流，结束时传上最终结果."""
    result: AssistantMessage | None = None
    async for event in source:
        target.push(event)
        if event["type"] == "done":
            result = event["message"]
        elif event["type"] == "error":
            result = event["error"]
    result_getter = getattr(source, "result", None)
    if callable(result_getter):
        result = await result_getter()
    target.end(result)


def lazy_stream(
    model: Model[Api],
    setup: Callable[[], Awaitable[AsyncIterable[AssistantMessageEvent]]],
    signal: Any = None,
) -> AssistantMessageEventStream:
    """立即返回流，``setup()`` 在后台执行；失败以 ``error`` 事件结束."""
    started_at = int(time.time() * 1000)
    outer = AssistantMessageEventStream()

    async def run() -> None:
        """跑一次流式调用，把初始化异常转成错误终态而不是抛出."""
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

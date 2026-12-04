"""AbortSignal 与 AbortController 实现，以及把操作与 signal 竞速的辅助。"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from typing import Any


class AbortError(Exception):
    """操作观察到已中止 signal 时抛出。"""

    def __init__(
        self, message: str = "The operation was aborted", *, reason: Any = None
    ) -> None:
        super().__init__(message)
        self.reason = reason


def _abort_error(reason: Any) -> BaseException:
    if isinstance(reason, BaseException):
        return reason
    return AbortError() if reason is None else AbortError(str(reason), reason=reason)


class AbortSignal:
    """最小 ``AbortSignal``：一次性标志加 ``abort`` 监听器。"""

    __slots__ = ("_listeners", "aborted", "reason")

    def __init__(self) -> None:
        self.aborted = False
        self.reason: Any = None
        self._listeners: list[tuple[Callable[[], None], bool]] = []

    def throw_if_aborted(self) -> None:
        if self.aborted:
            raise _abort_error(self.reason)

    def add_event_listener(
        self, event: str, listener: Callable[[], None], *, once: bool = False
    ) -> None:
        if event != "abort":
            raise ValueError(f"Unsupported event: {event}")
        self._listeners.append((listener, once))

    def remove_event_listener(self, event: str, listener: Callable[[], None]) -> None:
        if event != "abort":
            raise ValueError(f"Unsupported event: {event}")
        self._listeners = [
            entry for entry in self._listeners if entry[0] is not listener
        ]

    @staticmethod
    def any(signals: Sequence[AbortSignal]) -> AbortSignal:
        """任一输入中止时立即中止的组合 signal。

        组合 signal 中止后移除所有输入监听器；否则长生命周期输入 signal
        会保留指向已废弃组合 signal 的监听器。
        """
        combined = AbortSignal()
        listeners: list[tuple[AbortSignal, Callable[[], None]]] = []

        def cleanup() -> None:
            for source, listener in listeners:
                source.remove_event_listener("abort", listener)

        def abort(reason: Any) -> None:
            if combined.aborted:
                return
            combined._abort(reason)
            cleanup()

        for signal in signals:
            if signal.aborted:
                abort(signal.reason)
                return combined

            def listener(source: AbortSignal = signal) -> None:
                abort(source.reason)

            signal.add_event_listener("abort", listener, once=True)
            listeners.append((signal, listener))
        return combined

    @staticmethod
    def timeout(ms: int) -> AbortSignal:
        """在 ``ms`` 毫秒后中止的 signal。"""
        signal = AbortSignal()
        asyncio.get_running_loop().call_later(ms / 1000, signal._abort, AbortError())
        return signal

    def _abort(self, reason: Any) -> None:
        if self.aborted:
            return
        self.aborted = True
        self.reason = reason
        listeners, self._listeners = self._listeners, []
        for listener, _once in listeners:
            listener()


class AbortController:
    """DOM ``AbortSignal.any``：任一输入 signal 中止时立即中止。"""

    __slots__ = ("signal",)

    def __init__(self) -> None:
        self.signal = AbortSignal()

    def abort(self, reason: Any = None) -> None:
        self.signal._abort(AbortError() if reason is None else reason)


def abort_reason(signal: AbortSignal) -> BaseException:
    if signal.reason is not None:
        return (
            signal.reason
            if isinstance(signal.reason, BaseException)
            else AbortError(str(signal.reason))
        )
    return AbortError()


def operation_signal(signal: AbortSignal | None = None) -> AbortSignal:
    """为 signal 可选的公开 API 创建操作级 signal。"""
    return signal if signal is not None else AbortController().signal


async def race_with_abort_signal[T](operation: Awaitable[T], signal: AbortSignal) -> T:
    """signal 中止时停止等待操作。

    被放弃的 awaitable 会继续运行，其结果会被观察，因此后续失败总会被处理。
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
        # 等待时已中止：继续观察被放弃的任务。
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

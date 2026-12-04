"""中止信号与控制器。"""

import inspect
from collections.abc import Callable
from typing import Any


class AbortError(Exception):
    """由 :meth:`AbortSignal.throw_if_aborted` 抛出。"""

    def __init__(self, message: str = "The operation was aborted") -> None:
        super().__init__(message)
        self.name = "AbortError"


class AbortSignal:
    """只支持 abort 事件的中止信号。"""

    def __init__(self) -> None:
        self.aborted = False
        self.reason: Any = None
        self._listeners: list[tuple[Callable[[], Any], bool]] = []

    def add_event_listener(
        self,
        type: str,
        listener: Callable[[], Any],
        once: bool = False,
    ) -> None:
        """只处理 abort 事件；once 控制是否自动移除。"""
        if type != "abort":
            return
        if self.aborted:
            _fire(listener)
            return
        self._listeners.append((listener, once))

    def remove_event_listener(self, type: str, listener: Callable[[], Any]) -> None:
        """移除 abort 监听器。"""
        if type != "abort":
            return
        self._listeners = [
            (fn, once) for fn, once in self._listeners if fn is not listener
        ]

    def throw_if_aborted(self) -> None:
        """已中止时抛出 AbortError。"""
        if self.aborted:
            raise AbortError()

    def _fire(self) -> None:
        listeners = self._listeners
        self._listeners = []
        for listener, _once in listeners:
            _fire(listener)


def _fire(listener: Callable[[], Any]) -> None:
    try:
        result = listener()
        if inspect.iscoroutine(result):
            result.close()
    except Exception:  # noqa: BLE001, S110 - 监听器异常不得中断中止流程
        pass


class AbortController(AbortSignal):
    """可触发的终止信号；``signal`` 指向自身以保持调用方接口。"""

    @property
    def signal(self) -> AbortSignal:
        return self

    def abort(self, reason: Any = None) -> None:
        """触发信号并记录原因。"""
        if self.aborted:
            return
        self.aborted = True
        self.reason = reason
        self._fire()

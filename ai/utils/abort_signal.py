"""AbortSignal 与 AbortController 实现。"""

from collections.abc import Callable, Sequence
from typing import Any


class AbortError(Exception):
    """Raised when an operation observes an aborted signal."""

    def __init__(
        self, message: str = "The operation was aborted", *, reason: Any = None
    ) -> None:
        super().__init__(message)
        self.reason = reason


def _abort_error(reason: Any) -> BaseException:
    if isinstance(reason, BaseException):
        return reason
    return AbortError() if reason is None else AbortError(str(reason), reason=reason)


def _forward_abort(source: AbortSignal, target: AbortSignal) -> Callable[[], None]:
    def listener() -> None:
        target._abort(source.reason)

    return listener


class AbortSignal:
    """Minimal ``AbortSignal``: a one-shot flag plus ``abort`` listeners."""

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
        """DOM ``AbortSignal.any``: aborts as soon as any input signal aborts."""
        combined = AbortSignal()
        for signal in signals:
            if signal.aborted:
                combined._abort(signal.reason)
                return combined
            signal.add_event_listener(
                "abort", _forward_abort(signal, combined), once=True
            )
        return combined

    def _abort(self, reason: Any) -> None:
        if self.aborted:
            return
        self.aborted = True
        self.reason = reason
        listeners, self._listeners = self._listeners, []
        for listener, _once in listeners:
            listener()


class AbortController:
    """Minimal ``AbortController`` owning one :class:`AbortSignal`."""

    __slots__ = ("signal",)

    def __init__(self) -> None:
        self.signal = AbortSignal()

    def abort(self, reason: Any = None) -> None:
        self.signal._abort(AbortError() if reason is None else reason)

"""组合多个 abort signal。"""

from collections.abc import Callable, Sequence

from .abort_signal import AbortController, AbortSignal


class CombinedAbortSignal:
    """A merged signal plus the cleanup that detaches its listeners."""

    __slots__ = ("cleanup", "signal")

    def __init__(self, signal: AbortSignal | None, cleanup: Callable[[], None]) -> None:
        self.signal = signal
        self.cleanup = cleanup


def combine_abort_signals(signals: Sequence[AbortSignal | None]) -> CombinedAbortSignal:
    active_signals = [signal for signal in signals if signal is not None]
    if not active_signals:
        return CombinedAbortSignal(None, lambda: None)
    if len(active_signals) == 1:
        return CombinedAbortSignal(active_signals[0], lambda: None)

    controller = AbortController()
    listeners: list[tuple[AbortSignal, Callable[[], None]]] = []

    def abort(signal: AbortSignal) -> None:
        if not controller.signal.aborted:
            controller.abort(signal.reason)

    for signal in active_signals:
        if signal.aborted:
            abort(signal)
            break

        def listener(signal: AbortSignal = signal) -> None:
            abort(signal)

        signal.add_event_listener("abort", listener, once=True)
        listeners.append((signal, listener))

    def cleanup() -> None:
        for signal, listener in listeners:
            signal.remove_event_listener("abort", listener)

    return CombinedAbortSignal(controller.signal, cleanup)

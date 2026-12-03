"""Channel event bus for extensions."""

import asyncio
import inspect
import sys
from collections.abc import Awaitable, Callable
from typing import Protocol


class EventBus(Protocol):
    def emit(self, channel: str, data: object) -> None: ...

    def on(
        self, channel: str, handler: Callable[[object], object]
    ) -> Callable[[], None]: ...


class EventBusController(EventBus, Protocol):
    def clear(self) -> None: ...


async def _log_errors(channel: str, awaitable: Awaitable[object]) -> None:
    try:
        await awaitable  # type: ignore[misc]
    except Exception as err:  # noqa: BLE001 - mirrors console.error logging
        print(f"Event handler error ({channel}):", err, file=sys.stderr)


def _safe_handler(
    channel: str, handler: Callable[[object], object]
) -> Callable[[object], None]:
    """Wrap a handler so sync errors are logged and awaitables are drained."""

    def safe_handler(data: object) -> None:
        try:
            result = handler(data)
        except Exception as err:  # noqa: BLE001 - mirrors console.error logging
            print(f"Event handler error ({channel}):", err, file=sys.stderr)
            return
        if inspect.isawaitable(result):
            asyncio.ensure_future(_log_errors(channel, result))

    return safe_handler


class _EmitterController:
    """``EventEmitter``-backed controller matching ``create_event_bus()``."""

    def __init__(self) -> None:
        self._handlers: dict[str, list[Callable[[object], None]]] = {}

    def emit(self, channel: str, data: object) -> None:
        for handler in list(self._handlers.get(channel, ())):
            handler(data)

    def on(
        self, channel: str, handler: Callable[[object], object]
    ) -> Callable[[], None]:
        safe_handler = _safe_handler(channel, handler)
        self._handlers.setdefault(channel, []).append(safe_handler)

        def unsubscribe() -> None:
            handlers = self._handlers.get(channel)
            if handlers and safe_handler in handlers:
                handlers.remove(safe_handler)
            if handlers is not None and not handlers:
                self._handlers.pop(channel, None)

        return unsubscribe

    def clear(self) -> None:
        self._handlers.clear()


def create_event_bus() -> EventBusController:
    return _EmitterController()

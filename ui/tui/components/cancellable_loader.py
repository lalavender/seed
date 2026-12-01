"""Loader component that can be aborted with the cancel keybinding."""

import threading
from collections.abc import Callable

from ..input.keybindings import get_keybindings
from .loader import Loader


class AbortSignal:
    """Minimal AbortSignal equivalent backed by a threading event."""

    def __init__(self) -> None:
        """Create an unaborted signal."""
        self._event = threading.Event()

    @property
    def aborted(self) -> bool:
        return self._event.is_set()

    def _abort(self) -> None:
        self._event.set()


class CancellableLoader(Loader):
    """Loader that can be cancelled with Escape."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        """Create a loader and its abort signal."""
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self._abort_signal = AbortSignal()
        self.on_abort: Callable[[], None] | None = None

    @property
    def signal(self) -> AbortSignal:
        return self._abort_signal

    @property
    def aborted(self) -> bool:
        return self._abort_signal.aborted

    def handle_input(self, data: str) -> None:
        kb = get_keybindings()
        if kb.matches(data, "tui.select.cancel"):
            self._abort_signal._abort()
            if self.on_abort is not None:
                self.on_abort()

    def dispose(self) -> None:
        self.stop()

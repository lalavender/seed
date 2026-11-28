"""Terminal interface."""

import os
from collections.abc import Callable
from typing import Protocol, runtime_checkable

MOUSE_ENABLE_SEQUENCE = "\x1b[?1000h\x1b[?1006h"
MOUSE_DISABLE_SEQUENCE = "\x1b[?1006l\x1b[?1000l"


def mouse_reporting_enabled() -> bool:
    """Return whether the app should capture terminal mouse events.

    Mouse reporting is opt-in so terminal-native drag selection and copying keep
    working by default.
    """
    value = os.environ.get("SEED_TUI_MOUSE", "").strip().lower()
    return value in ("1", "true", "on", "yes")


@runtime_checkable
class Terminal(Protocol):
    """Minimal terminal interface used by the TUI renderer."""

    def start(
        self,
        on_input: Callable[[str], None],
        on_resize: Callable[[], None],
    ) -> None:
        """Start input handling and register resize notifications."""
        ...

    def stop(self) -> None:
        """Stop input handling and restore terminal state."""
        ...

    async def drain_input(self, max_ms: int = 1000, idle_ms: int = 50) -> None:
        """Drain pending stdin before exiting.

        Prevents Kitty key-release events from leaking to the parent shell over
        slow SSH connections.
        """
        ...

    def write(self, data: str) -> None:
        """Write output to the terminal."""
        ...

    @property
    def columns(self) -> int:
        """Current terminal width in columns."""
        ...

    @property
    def rows(self) -> int:
        """Current terminal height in rows."""
        ...

    @property
    def kitty_protocol_active(self) -> bool:
        """Whether the Kitty keyboard protocol is active."""
        ...

    def move_by(self, lines: int) -> None:
        """Move the cursor up (negative) or down (positive) by ``lines``."""
        ...

    def hide_cursor(self) -> None:
        """Hide the hardware cursor."""
        ...

    def show_cursor(self) -> None:
        """Show the hardware cursor."""
        ...

    def clear_line(self) -> None:
        """Clear the current line."""
        ...

    def clear_from_cursor(self) -> None:
        """Clear from the cursor to the end of the screen."""
        ...

    def clear_screen(self) -> None:
        """Clear the entire screen and move to (0, 0)."""
        ...

    def set_title(self, title: str) -> None:
        """Set the terminal window title."""
        ...

    def set_progress(self, active: bool) -> None:
        """Show or clear the OSC 9;4 progress indicator."""
        ...

"""In-memory terminal for tests.

The upstream implementation uses ``@xterm/headless``. This port uses ``pyte``
to provide a comparable ANSI screen model without a native dependency.
"""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass

import pyte

from ..terminal import (
    MOUSE_DISABLE_SEQUENCE,
    MOUSE_ENABLE_SEQUENCE,
    Terminal,
    mouse_reporting_enabled,
)


@dataclass(frozen=True, slots=True)
class CursorPosition:
    """Zero-based cursor position in the virtual viewport."""

    x: int
    y: int


class VirtualTerminal(Terminal):
    """Terminal double backed by a ``pyte.HistoryScreen``."""

    def __init__(self, columns: int = 80, rows: int = 24) -> None:
        """Create a virtual screen with the given dimensions."""
        self._columns = columns
        self._rows = rows
        self._input_handler: Callable[[str], None] | None = None
        self._resize_handler: Callable[[], None] | None = None
        self._mouse_reporting = mouse_reporting_enabled()
        self.writes: list[str] = []

        self._screen = pyte.HistoryScreen(columns, rows, history=1000)
        self._stream = pyte.Stream(self._screen)

    @property
    def output(self) -> str:
        """All bytes written to the terminal, concatenated."""
        return "".join(self.writes)

    def start(
        self,
        on_input: Callable[[str], None],
        on_resize: Callable[[], None],
    ) -> None:
        self._input_handler = on_input
        self._resize_handler = on_resize
        self.write("\x1b[?2004h")
        if self._mouse_reporting:
            self.write(MOUSE_ENABLE_SEQUENCE)

    def stop(self) -> None:
        if self._mouse_reporting:
            self.write(MOUSE_DISABLE_SEQUENCE)
        self.write("\x1b[?2004l")
        self._input_handler = None
        self._resize_handler = None

    async def drain_input(self, max_ms: int = 1000, idle_ms: int = 50) -> None:
        return None

    def write(self, data: str) -> None:
        self.writes.append(data)
        with suppress(Exception):
            # pyte rejects a few private-mode reports (DSR 996, cell-size query
            # responses). The raw output is still recorded for assertions; the
            # screen model simply skips the unsupported sequence.
            self._stream.feed(data)

    @property
    def columns(self) -> int:
        return self._columns

    @property
    def rows(self) -> int:
        return self._rows

    @property
    def kitty_protocol_active(self) -> bool:
        # Upstream VirtualTerminal reports Kitty mode as active for tests.
        return True

    def move_by(self, lines: int) -> None:
        if lines > 0:
            self.write(f"\x1b[{lines}B")
        elif lines < 0:
            self.write(f"\x1b[{-lines}A")

    def hide_cursor(self) -> None:
        self.write("\x1b[?25l")

    def show_cursor(self) -> None:
        self.write("\x1b[?25h")

    def clear_line(self) -> None:
        self.write("\x1b[K")

    def clear_from_cursor(self) -> None:
        self.write("\x1b[J")

    def clear_screen(self) -> None:
        self.write("\x1b[2J\x1b[H")

    def set_title(self, title: str) -> None:
        self.write(f"\x1b]0;{title}\x07")

    def set_progress(self, active: bool) -> None:
        return None

    # ------------------------------------------------------------------
    # Test-specific helpers
    # ------------------------------------------------------------------

    def send_input(self, data: str) -> None:
        if self._input_handler is not None:
            self._input_handler(data)

    def resize(self, columns: int, rows: int) -> None:
        self._columns = columns
        self._rows = rows
        self._screen.resize(rows, columns)
        if self._resize_handler is not None:
            self._resize_handler()

    async def flush(self) -> None:
        return None

    def get_viewport(self) -> list[str]:
        return list(self._screen.display)

    def get_scroll_buffer(self) -> list[str]:
        history_lines = [self._line_to_text(line) for line in self._screen.history.top]
        return history_lines + self.get_viewport()

    def clear(self) -> None:
        self._screen.reset()
        self.writes.clear()

    def reset(self) -> None:
        self._screen.reset()
        self.writes.clear()

    def get_cursor_position(self) -> CursorPosition:
        return CursorPosition(self._screen.cursor.x, self._screen.cursor.y)

    async def wait_for_render(self) -> None:
        await asyncio.sleep(0)
        await self.flush()

    def _line_to_text(self, line: dict[int, pyte.screens.Char]) -> str:
        chars = [
            line[index].data if index in line else " " for index in range(self._columns)
        ]
        return "".join(chars)

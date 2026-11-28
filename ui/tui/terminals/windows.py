"""Windows terminal driver.

Uses ``ctypes`` against ``kernel32`` and a reader thread on stdin for the console
mode and VT input. The interactive path can only be exercised on Windows;
importing this module is safe everywhere.
"""

import asyncio
import ctypes
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from ctypes import wintypes
from typing import Any

from ..input.buffer import StdinBuffer, StdinBufferOptions
from ..input.keys import set_kitty_protocol_active
from ..terminal import (
    MOUSE_DISABLE_SEQUENCE,
    MOUSE_ENABLE_SEQUENCE,
    Terminal,
    mouse_reporting_enabled,
)

ENABLE_PROCESSED_INPUT = 0x0001
ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200
ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
ENABLE_WRAP_AT_EOL_OUTPUT = 0x0002
DISABLE_NEWLINE_AUTO_RETURN = 0x0008

STD_INPUT_HANDLE = -10
STD_OUTPUT_HANDLE = -11

KITTY_KEYBOARD_PROTOCOL_QUERY = "\x1b[>7u\x1b[?u\x1b[c"
TERMINAL_PROGRESS_ACTIVE_SEQUENCE = "\x1b]9;4;3\x07"
TERMINAL_PROGRESS_CLEAR_SEQUENCE = "\x1b]9;4;0;\x07"


class _ConsoleMode:
    """Save/restore Windows console input and output modes."""

    def __init__(self) -> None:
        self._kernel32: Any = None
        self._stdin: Any = None
        self._stdout: Any = None
        self._saved_in: int | None = None
        self._saved_out: int | None = None

    @property
    def available(self) -> bool:
        return sys.platform == "win32"

    def enable(self) -> None:
        if not self.available:
            return
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        self._kernel32.GetStdHandle.restype = wintypes.HANDLE
        self._kernel32.GetConsoleMode.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self._kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]

        self._stdin = self._kernel32.GetStdHandle(STD_INPUT_HANDLE)
        self._stdout = self._kernel32.GetStdHandle(STD_OUTPUT_HANDLE)

        mode = wintypes.DWORD()
        if self._kernel32.GetConsoleMode(self._stdin, ctypes.byref(mode)):
            self._saved_in = int(mode.value)
            new_mode = (
                self._saved_in | ENABLE_VIRTUAL_TERMINAL_INPUT
            ) & ~ENABLE_PROCESSED_INPUT
            self._kernel32.SetConsoleMode(self._stdin, new_mode)
        if self._kernel32.GetConsoleMode(self._stdout, ctypes.byref(mode)):
            self._saved_out = int(mode.value)
            new_mode = (
                self._saved_out
                | ENABLE_VIRTUAL_TERMINAL_PROCESSING
                | DISABLE_NEWLINE_AUTO_RETURN
            )
            self._kernel32.SetConsoleMode(self._stdout, new_mode)

    def restore(self) -> None:
        if self._kernel32 is None:
            return
        if self._saved_in is not None:
            self._kernel32.SetConsoleMode(self._stdin, self._saved_in)
            self._saved_in = None
        if self._saved_out is not None:
            self._kernel32.SetConsoleMode(self._stdout, self._saved_out)
            self._saved_out = None


class WindowsTerminal(Terminal):
    """Terminal backed by the Windows console."""

    def __init__(self, input_fd: int = 0, output_fd: int = 1) -> None:
        """Create a Windows console terminal driver."""
        self.input_fd = input_fd
        self.output_fd = output_fd
        self._console = _ConsoleMode()
        self._input_handler: Callable[[str], None] | None = None
        self._resize_handler: Callable[[], None] | None = None
        self._running = False
        self._reader_thread: threading.Thread | None = None
        self._resize_thread: threading.Thread | None = None
        self._stdin_buffer: StdinBuffer | None = None
        self._kitty_protocol_active = False
        self._modify_other_keys_active = False
        self._progress_active = False
        self._mouse_reporting = mouse_reporting_enabled()
        self._last_size = (0, 0)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(
        self,
        on_input: Callable[[str], None],
        on_resize: Callable[[], None],
    ) -> None:
        if os.name != "nt":
            raise RuntimeError("WindowsTerminal requires Windows")
        if self._running:
            return
        self._input_handler = on_input
        self._resize_handler = on_resize
        self._console.enable()

        self.write("\x1b[?2004h")
        if self._mouse_reporting:
            self.write(MOUSE_ENABLE_SEQUENCE)
        self.write(KITTY_KEYBOARD_PROTOCOL_QUERY)

        self._stdin_buffer = StdinBuffer(StdinBufferOptions(timeout=10))
        self._stdin_buffer.on("data", self._on_data)
        self._stdin_buffer.on("paste", self._on_paste)

        self._running = True
        self._reader_thread = threading.Thread(
            target=self._read_loop, name="seed-tui-win-input", daemon=True
        )
        self._reader_thread.start()
        self._resize_thread = threading.Thread(
            target=self._resize_loop, name="seed-tui-win-resize", daemon=True
        )
        self._resize_thread.start()

    def stop(self) -> None:
        self._running = False
        thread = self._reader_thread
        self._reader_thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=0.5)
        resize_thread = self._resize_thread
        self._resize_thread = None
        if (
            resize_thread is not None
            and resize_thread is not threading.current_thread()
        ):
            resize_thread.join(timeout=0.5)

        if self._stdin_buffer is not None:
            self._stdin_buffer.destroy()
            self._stdin_buffer = None

        if self._kitty_protocol_active or self._modify_other_keys_active:
            with suppress(OSError):
                self.write("\x1b[<u")
        self._kitty_protocol_active = False
        self._modify_other_keys_active = False
        set_kitty_protocol_active(False)

        with suppress(OSError):
            if self._mouse_reporting:
                self.write(MOUSE_DISABLE_SEQUENCE)
            self.write("\x1b[?2004l")
        self._console.restore()
        self._input_handler = None
        self._resize_handler = None

    async def drain_input(self, max_ms: int = 1000, idle_ms: int = 50) -> None:
        end = time.monotonic() + max_ms / 1000.0
        while time.monotonic() < end:
            await asyncio.sleep(min(idle_ms, max(0.0, end - time.monotonic())))

    # ------------------------------------------------------------------
    # Input
    # ------------------------------------------------------------------

    def _on_data(self, sequence: str) -> None:
        match = re.fullmatch(r"\x1b\[\?(\d+)u", sequence)
        if match:
            if int(match.group(1)) != 0:
                self._kitty_protocol_active = True
                set_kitty_protocol_active(True)
            return
        if re.fullmatch(r"\x1b\[\?[\d;]*c", sequence):
            return
        handler = self._input_handler
        if handler is not None:
            handler(sequence)

    def _on_paste(self, content: str) -> None:
        handler = self._input_handler
        if handler is not None:
            handler(f"\x1b[200~{content}\x1b[201~")

    def _read_loop(self) -> None:
        while self._running:
            try:
                chunk = os.read(self.input_fd, 4096)
            except OSError:
                break
            if not chunk:
                time.sleep(0.005)
                continue
            buffer = self._stdin_buffer
            if buffer is not None:
                buffer.process(chunk)

    def _resize_loop(self) -> None:
        while self._running:
            size = (self.columns, self.rows)
            if size != self._last_size:
                self._last_size = size
                handler = self._resize_handler
                if handler is not None:
                    handler()
            time.sleep(0.1)

    # ------------------------------------------------------------------
    # Output
    # ------------------------------------------------------------------

    def write(self, data: str) -> None:
        if not data:
            return
        os.write(self.output_fd, data.encode("utf-8", errors="replace"))

    @property
    def columns(self) -> int:
        try:
            return os.get_terminal_size(self.output_fd).columns
        except OSError:
            return int(os.environ.get("COLUMNS", "80") or 80)

    @property
    def rows(self) -> int:
        try:
            return os.get_terminal_size(self.output_fd).lines
        except OSError:
            return int(os.environ.get("LINES", "24") or 24)

    @property
    def kitty_protocol_active(self) -> bool:
        return self._kitty_protocol_active

    @property
    def modify_other_keys_active(self) -> bool:
        return self._modify_other_keys_active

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
        if active:
            self.write(TERMINAL_PROGRESS_ACTIVE_SEQUENCE)
            self._progress_active = True
        elif self._progress_active:
            self.write(TERMINAL_PROGRESS_CLEAR_SEQUENCE)
            self._progress_active = False

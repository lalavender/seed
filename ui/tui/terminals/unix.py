"""Unix terminal driver.

Input is read on a daemon thread so the terminal exposes a callback API. The UI
layer is responsible for marshalling callbacks onto its own thread if it
requires single-threaded state mutation.
"""

import asyncio
import codecs
import os
import re
import select
import signal
import sys
import termios
import threading
import time
import tty
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from ..input.buffer import StdinBuffer, StdinBufferOptions
from ..input.keys import set_kitty_protocol_active
from ..input.native_modifiers import is_native_modifier_pressed
from ..terminal import (
    MOUSE_DISABLE_SEQUENCE,
    MOUSE_ENABLE_SEQUENCE,
    Terminal,
    mouse_reporting_enabled,
)

KITTY_KEYBOARD_PROTOCOL_QUERY = "\x1b[>7u\x1b[?u\x1b[c"
DESIRED_KITTY_KEYBOARD_PROTOCOL_FLAGS = 7
KEYBOARD_PROTOCOL_RESPONSE_FRAGMENT_TIMEOUT_MS = 150
TERMINAL_PROGRESS_KEEPALIVE_S = 1.0
TERMINAL_PROGRESS_ACTIVE_SEQUENCE = "\x1b]9;4;3\x07"
TERMINAL_PROGRESS_CLEAR_SEQUENCE = "\x1b]9;4;0;\x07"
APPLE_TERMINAL_SHIFT_ENTER_SEQUENCE = "\x1b[13;2u"


def parse_keyboard_protocol_negotiation_sequence(
    sequence: str,
) -> tuple[str, int] | None:
    """Parse a Kitty flags response or a DA response.

    Returns ``("kitty-flags", flags)``, ``("device-attributes", 0)`` or ``None``.
    """
    match = re.fullmatch(r"\x1b\[\?(\d+)u", sequence)
    if match:
        return "kitty-flags", int(match.group(1))
    if re.fullmatch(r"\x1b\[\?[\d;]*c", sequence):
        return "device-attributes", 0
    return None


def is_keyboard_protocol_negotiation_sequence_prefix(sequence: str) -> bool:
    """Return whether ``sequence`` could still become a negotiation reply."""
    return sequence == "\x1b[" or re.fullmatch(r"\x1b\[\?[\d;]*", sequence) is not None


def is_apple_terminal_session() -> bool:
    """Return whether the process is running in macOS Terminal.app."""
    return (
        sys.platform == "darwin" and os.environ.get("TERM_PROGRAM") == "Apple_Terminal"
    )


def normalize_apple_terminal_input(
    data: str,
    is_apple_terminal: bool,
    is_shift_pressed: bool,
) -> str:
    """Rewrite Apple Terminal Return to CSI-u Shift+Enter when Shift is held."""
    if is_apple_terminal and data == "\r" and is_shift_pressed:
        return APPLE_TERMINAL_SHIFT_ENTER_SEQUENCE
    return data


class UnixTerminal(Terminal):
    """Terminal backed by file descriptors on POSIX systems."""

    def __init__(self, input_fd: int = 0, output_fd: int = 1) -> None:
        """Create a terminal driver around the given file descriptors."""
        self.input_fd = input_fd
        self.output_fd = output_fd

        self._input_handler: Callable[[str], None] | None = None
        self._resize_handler: Callable[[], None] | None = None

        self._running = False
        self._reader_thread: threading.Thread | None = None
        self._saved_attrs: list[Any] | None = None
        self._old_sigwinch: Any = None
        self._sigwinch_installed = False

        self._progress_timer: threading.Timer | None = None
        self._progress_active = False
        self._kitty_protocol_active = False
        self._modify_other_keys_active = False
        self._last_input_at = time.monotonic()
        self._mouse_reporting = mouse_reporting_enabled()
        self._write_log_path = self._resolve_write_log_path()

        self._stdin_buffer: StdinBuffer | None = None
        self._keyboard_protocol_pushed = False
        self._keyboard_protocol_buffer = ""
        self._keyboard_protocol_flush_timer: threading.Timer | None = None

    def _resolve_write_log_path(self) -> Path | None:
        env = os.environ.get("SEED_TUI_WRITE_LOG", "")
        if not env:
            return None
        path = Path(env)
        try:
            if path.is_dir():
                timestamp = time.strftime("%Y-%m-%d_%H-%M-%S")
                return path / f"tui-{timestamp}-{os.getpid()}.log"
        except OSError:
            pass
        return path

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(
        self,
        on_input: Callable[[str], None],
        on_resize: Callable[[], None],
    ) -> None:
        if self._running:
            return

        self._input_handler = on_input
        self._resize_handler = on_resize

        if os.isatty(self.input_fd):
            self._saved_attrs = termios.tcgetattr(self.input_fd)
            tty.setraw(self.input_fd)

        self.write("\x1b[?2004h")
        if self._mouse_reporting:
            self.write(MOUSE_ENABLE_SEQUENCE)

        if threading.current_thread() is threading.main_thread():
            self._old_sigwinch = signal.getsignal(signal.SIGWINCH)
            signal.signal(signal.SIGWINCH, self._handle_sigwinch)
            self._sigwinch_installed = True

        self._running = True
        self._setup_stdin_buffer()
        self._reader_thread = threading.Thread(
            target=self._read_loop, name="seed-tui-input", daemon=True
        )
        self._reader_thread.start()

        self._keyboard_protocol_pushed = True
        self._clear_keyboard_protocol_buffer()
        self.write(KITTY_KEYBOARD_PROTOCOL_QUERY)

        if self._sigwinch_installed:
            with suppress(OSError):
                os.kill(os.getpid(), signal.SIGWINCH)

    def stop(self) -> None:
        self._running = False
        thread = self._reader_thread
        self._reader_thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=0.5)

        self._clear_progress(write_clear=False)
        should_disable_kitty = (
            self._keyboard_protocol_pushed or self._kitty_protocol_active
        )
        self._clear_keyboard_protocol_buffer()
        if self._stdin_buffer is not None:
            self._stdin_buffer.destroy()
            self._stdin_buffer = None

        if self._sigwinch_installed:
            signal.signal(signal.SIGWINCH, self._old_sigwinch)
            self._sigwinch_installed = False
            self._old_sigwinch = None

        self._input_handler = None
        self._resize_handler = None

        with suppress(OSError):
            if self._mouse_reporting:
                self.write(MOUSE_DISABLE_SEQUENCE)
            self.write("\x1b[?2004l")

        if self._saved_attrs is not None:
            try:
                termios.tcsetattr(self.input_fd, termios.TCSANOW, self._saved_attrs)
            finally:
                self._saved_attrs = None

        if should_disable_kitty:
            with suppress(OSError):
                self.write("\x1b[<u")
        self._keyboard_protocol_pushed = False
        if self._modify_other_keys_active:
            with suppress(OSError):
                self.write("\x1b[>4;0m")
        self._kitty_protocol_active = False
        self._modify_other_keys_active = False
        set_kitty_protocol_active(False)

    async def drain_input(self, max_ms: int = 1000, idle_ms: int = 50) -> None:
        should_disable_kitty = (
            self._keyboard_protocol_pushed or self._kitty_protocol_active
        )
        self._clear_keyboard_protocol_buffer()
        if should_disable_kitty:
            self.write("\x1b[<u")
            self._keyboard_protocol_pushed = False
            self._kitty_protocol_active = False
            set_kitty_protocol_active(False)
        if self._modify_other_keys_active:
            self.write("\x1b[>4;0m")
            self._modify_other_keys_active = False

        previous_handler = self._input_handler
        self._input_handler = None
        last_data = self._last_input_at
        end_time = time.monotonic() + max_ms / 1000.0

        try:
            while True:
                now = time.monotonic()
                time_left = end_time - now
                if time_left <= 0:
                    break
                if self._last_input_at != last_data:
                    last_data = self._last_input_at
                if now - last_data >= idle_ms / 1000.0:
                    break
                await asyncio.sleep(min(idle_ms / 1000.0, time_left))
        finally:
            self._input_handler = previous_handler

    # ------------------------------------------------------------------
    # Input
    # ------------------------------------------------------------------

    def _setup_stdin_buffer(self) -> None:
        buffer = StdinBuffer(StdinBufferOptions(timeout=10))
        buffer.on("data", self._on_data_sequence)
        buffer.on("paste", self._on_paste)
        self._stdin_buffer = buffer

    def _on_data_sequence(self, sequence: str) -> None:
        negotiation = self._read_keyboard_protocol_sequence(sequence)
        if negotiation == "pending":
            self._schedule_keyboard_protocol_buffer_flush()
            return
        if isinstance(negotiation, tuple):
            self._handle_keyboard_protocol_sequence(negotiation)
            return
        self._forward_input_sequence(sequence)

    def _on_paste(self, content: str) -> None:
        handler = self._input_handler
        if handler is not None:
            handler(f"\x1b[200~{content}\x1b[201~")

    def _read_keyboard_protocol_sequence(
        self, sequence: str
    ) -> tuple[str, int] | str | None:
        if self._keyboard_protocol_buffer:
            combined = self._keyboard_protocol_buffer + sequence
            negotiation = parse_keyboard_protocol_negotiation_sequence(combined)
            if negotiation is not None:
                self._clear_keyboard_protocol_buffer()
                return negotiation
            if is_keyboard_protocol_negotiation_sequence_prefix(combined):
                self._set_keyboard_protocol_buffer(combined)
                return "pending"
            self._flush_keyboard_protocol_buffer()

        negotiation = parse_keyboard_protocol_negotiation_sequence(sequence)
        if negotiation is not None:
            return negotiation
        if is_keyboard_protocol_negotiation_sequence_prefix(sequence):
            self._set_keyboard_protocol_buffer(sequence)
            return "pending"
        return None

    def _handle_keyboard_protocol_sequence(self, negotiation: tuple[str, int]) -> None:
        kind, flags = negotiation
        self._clear_keyboard_protocol_buffer()
        if kind == "kitty-flags":
            if flags != 0:
                self._disable_modify_other_keys()
                if not self._kitty_protocol_active:
                    self._kitty_protocol_active = True
                    set_kitty_protocol_active(True)
            else:
                self._enable_modify_other_keys()
            return
        if not self._kitty_protocol_active:
            self._enable_modify_other_keys()

    def _set_keyboard_protocol_buffer(self, sequence: str) -> None:
        self._clear_keyboard_protocol_buffer_timer()
        self._keyboard_protocol_buffer = sequence

    def _clear_keyboard_protocol_buffer(self) -> None:
        self._clear_keyboard_protocol_buffer_timer()
        self._keyboard_protocol_buffer = ""

    def _flush_keyboard_protocol_buffer(self) -> None:
        if not self._keyboard_protocol_buffer:
            return
        sequence = self._keyboard_protocol_buffer
        self._clear_keyboard_protocol_buffer()
        self._forward_input_sequence(sequence)

    def _schedule_keyboard_protocol_buffer_flush(self) -> None:
        if (
            not self._keyboard_protocol_buffer
            or self._keyboard_protocol_flush_timer is not None
        ):
            return

        def flush() -> None:
            self._keyboard_protocol_flush_timer = None
            self._flush_keyboard_protocol_buffer()

        timer = threading.Timer(
            KEYBOARD_PROTOCOL_RESPONSE_FRAGMENT_TIMEOUT_MS / 1000.0, flush
        )
        timer.daemon = True
        self._keyboard_protocol_flush_timer = timer
        timer.start()

    def _clear_keyboard_protocol_buffer_timer(self) -> None:
        timer = self._keyboard_protocol_flush_timer
        self._keyboard_protocol_flush_timer = None
        if timer is not None:
            timer.cancel()

    def _forward_input_sequence(self, sequence: str) -> None:
        handler = self._input_handler
        if handler is None:
            return
        is_apple = sequence == "\r" and is_apple_terminal_session()
        data = normalize_apple_terminal_input(
            sequence,
            is_apple,
            is_apple and is_native_modifier_pressed("shift"),
        )
        handler(data)

    def _enable_modify_other_keys(self) -> None:
        if self._kitty_protocol_active or self._modify_other_keys_active:
            return
        self.write("\x1b[>4;2m")
        self._modify_other_keys_active = True

    def _disable_modify_other_keys(self) -> None:
        if not self._modify_other_keys_active:
            return
        self.write("\x1b[>4;0m")
        self._modify_other_keys_active = False

    def _read_loop(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        while self._running:
            try:
                ready, _, _ = select.select([self.input_fd], [], [], 0.1)
            except OSError, ValueError:
                break
            if not ready:
                continue
            try:
                chunk = os.read(self.input_fd, 4096)
            except BlockingIOError:
                continue
            except OSError:
                break
            if not chunk:
                break
            self._last_input_at = time.monotonic()
            text = decoder.decode(chunk)
            if text:
                buffer = self._stdin_buffer
                if buffer is not None:
                    buffer.process(text)
                else:
                    handler = self._input_handler
                    if handler is not None:
                        handler(text)

    def _handle_sigwinch(self, _signum: int, _frame: Any) -> None:
        handler = self._resize_handler
        if handler is not None:
            handler()

    # ------------------------------------------------------------------
    # Output
    # ------------------------------------------------------------------

    def write(self, data: str) -> None:
        if not data:
            return
        encoded = data.encode("utf-8")
        view = memoryview(encoded)
        while view:
            written = os.write(self.output_fd, view)
            view = view[written:]

        if self._write_log_path is not None:
            try:
                self._write_log_path.parent.mkdir(parents=True, exist_ok=True)
                with self._write_log_path.open("a", encoding="utf-8") as log:
                    log.write(data)
            except OSError:
                pass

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
            if self._progress_timer is None:
                self._schedule_progress_tick()
        else:
            self._clear_progress(write_clear=True)

    def _schedule_progress_tick(self) -> None:
        timer = threading.Timer(TERMINAL_PROGRESS_KEEPALIVE_S, self._progress_tick)
        timer.daemon = True
        self._progress_timer = timer
        timer.start()

    def _progress_tick(self) -> None:
        if not self._progress_active:
            return
        try:
            self.write(TERMINAL_PROGRESS_ACTIVE_SEQUENCE)
        finally:
            if self._progress_active:
                self._schedule_progress_tick()
            else:
                self._progress_timer = None

    def _clear_progress(self, *, write_clear: bool) -> None:
        was_active = self._progress_active
        self._progress_active = False
        timer = self._progress_timer
        self._progress_timer = None
        if timer is not None:
            timer.cancel()
        if write_clear and was_active:
            self.write(TERMINAL_PROGRESS_CLEAR_SEQUENCE)

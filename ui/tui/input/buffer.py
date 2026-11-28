"""Buffers stdin input and emits complete sequences.

Stdin chunks can split escape sequences (mouse reports, Kitty CSI-u events,
bracketed paste), so incomplete data stays buffered until the sequence completes
or the timeout expires.
"""

import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

ESC = "\x1b"
BRACKETED_PASTE_START = "\x1b[200~"
BRACKETED_PASTE_END = "\x1b[201~"

SequenceStatus = Literal["complete", "incomplete", "not-escape"]
StdinBufferEvent = Literal["data", "paste"]
EventHandler = Callable[[str], None]

_SGR_MOUSE_RE = re.compile(r"<\d+;\d+;\d+[Mm]")
_UNMODIFIED_KITTY_PRINTABLE_RE = re.compile(r"\x1b\[(\d+)(?::\d*)?(?::\d+)?u")
_ESCAPE_STARTERS = frozenset("[]OP_")


@dataclass(frozen=True, slots=True)
class StdinBufferOptions:
    """Options for :class:`StdinBuffer`.

    ``timeout`` is the maximum time in milliseconds to wait for sequence
    completion (upstream default: 10ms). After it elapses the buffered data is
    flushed even if incomplete.
    """

    timeout: float = 10.0


def _is_complete_csi_sequence(data: str) -> SequenceStatus:
    """Check whether a CSI sequence is complete."""
    if not data.startswith(ESC + "["):
        return "complete"
    if len(data) < 3:
        return "incomplete"

    payload = data[2:]
    last_char = payload[-1]
    if 0x40 <= ord(last_char) <= 0x7E:
        # SGR mouse: ESC[<B;X;Ym — only complete once all fields are present.
        if payload.startswith("<"):
            return "complete" if _SGR_MOUSE_RE.fullmatch(payload) else "incomplete"
        return "complete"
    return "incomplete"


def _is_complete_osc_sequence(data: str) -> SequenceStatus:
    """Check whether an OSC sequence is complete (ST or BEL terminated)."""
    if not data.startswith(ESC + "]"):
        return "complete"
    if data.endswith((ESC + "\\", "\x07")):
        return "complete"
    return "incomplete"


def _is_complete_dcs_sequence(data: str) -> SequenceStatus:
    r"""Check whether a DCS sequence is complete (ESC \ terminated)."""
    if not data.startswith(ESC + "P"):
        return "complete"
    if data.endswith(ESC + "\\"):
        return "complete"
    return "incomplete"


def _is_complete_apc_sequence(data: str) -> SequenceStatus:
    r"""Check whether an APC sequence is complete (ESC \ terminated)."""
    if not data.startswith(ESC + "_"):
        return "complete"
    if data.endswith(ESC + "\\"):
        return "complete"
    return "incomplete"


def _is_complete_sequence(data: str) -> SequenceStatus:
    """Check whether a string is a complete escape sequence or needs more data."""
    if not data.startswith(ESC):
        return "not-escape"
    if len(data) == 1:
        return "incomplete"

    after_esc = data[1:]
    if after_esc.startswith("["):
        # Old-style mouse is ESC[M followed by exactly three payload characters.
        if after_esc.startswith("[M"):
            return "complete" if len(data) >= 6 else "incomplete"
        return _is_complete_csi_sequence(data)
    if after_esc.startswith("]"):
        return _is_complete_osc_sequence(data)
    if after_esc.startswith("P"):
        return _is_complete_dcs_sequence(data)
    if after_esc.startswith("_"):
        return _is_complete_apc_sequence(data)
    if after_esc.startswith("O"):
        return "complete" if len(after_esc) >= 2 else "incomplete"
    if len(after_esc) == 1:
        return "complete"
    # Unknown escape sequence - treat as complete.
    return "complete"


def _parse_unmodified_kitty_printable_codepoint(sequence: str) -> int | None:
    """Return the printable codepoint of an unmodified Kitty CSI-u sequence."""
    match = _UNMODIFIED_KITTY_PRINTABLE_RE.fullmatch(sequence)
    if match is None:
        return None
    codepoint = int(match.group(1))
    return codepoint if codepoint >= 32 else None


def _extract_complete_sequences(buffer: str) -> tuple[list[str], str]:
    """Split the accumulated buffer into complete sequences and a remainder."""
    sequences: list[str] = []
    pos = 0
    length = len(buffer)

    while pos < length:
        remaining = buffer[pos:]

        if not remaining.startswith(ESC):
            sequences.append(remaining[0])
            pos += 1
            continue

        seq_end = 1
        while seq_end <= len(remaining):
            candidate = remaining[:seq_end]
            status = _is_complete_sequence(candidate)

            if status == "complete":
                # WezTerm with enable_kitty_keyboard sends the Escape key press as
                # a raw ESC and the release as a Kitty CSI-u sequence, concatenated
                # as ESC ESC [27;...u. ESC ESC alone is a complete meta-key
                # sequence, so only emit the first ESC when the next character
                # would begin a new escape sequence.
                if candidate == ESC + ESC and seq_end < len(remaining):
                    next_char = remaining[seq_end]
                    if next_char in _ESCAPE_STARTERS:
                        sequences.append(ESC)
                        pos += 1
                        break
                sequences.append(candidate)
                pos += seq_end
                break
            if status == "incomplete":
                seq_end += 1
                continue
            # Should not happen when starting with ESC.
            sequences.append(candidate)
            pos += seq_end
            break

        if seq_end > len(remaining):
            return sequences, remaining

    return sequences, ""


class StdinBuffer:
    """Buffer stdin data and emit complete sequences via ``data`` events.

    ``paste`` events carry the content of complete bracketed pastes. Python has
    no ``EventEmitter``; listeners are stored per event name (see :meth:`on`).
    """

    def __init__(self, options: StdinBufferOptions | None = None) -> None:
        """Create a buffer with the given flush timeout."""
        self._timeout_ms = (options or StdinBufferOptions()).timeout
        self._buffer = ""
        self._timeout: threading.Timer | None = None
        self._timeout_token = 0
        self._paste_mode = False
        self._paste_buffer = ""
        self._pending_kitty_printable_codepoint: int | None = None
        self._listeners: dict[StdinBufferEvent, list[EventHandler]] = {
            "data": [],
            "paste": [],
        }
        self._lock = threading.RLock()

    # -- events ---------------------------------------------------------

    def on(self, event: StdinBufferEvent, handler: EventHandler) -> None:
        """Register ``handler`` for ``event`` (``"data"`` or ``"paste"``)."""
        self._listeners[event].append(handler)

    def off(self, event: StdinBufferEvent, handler: EventHandler) -> None:
        """Remove a previously registered handler."""
        handlers = self._listeners[event]
        if handler in handlers:
            handlers.remove(handler)

    def _emit(self, event: StdinBufferEvent, data: str) -> None:
        for handler in tuple(self._listeners[event]):
            handler(data)

    # -- input ----------------------------------------------------------

    def process(self, data: str | bytes | bytearray) -> None:
        """Feed input data into the buffer."""
        with self._lock:
            self._cancel_timeout()

            text = _decode_input(data)

            if text == "" and self._buffer == "":
                self._emit_data_sequence("")
                return

            self._buffer += text

            if self._paste_mode:
                self._paste_buffer += self._buffer
                self._buffer = ""
                remaining = self._consume_paste_end()
                if remaining:
                    self.process(remaining)
                return

            start_index = self._buffer.find(BRACKETED_PASTE_START)
            if start_index != -1:
                if start_index > 0:
                    before_paste = self._buffer[:start_index]
                    for sequence in _extract_complete_sequences(before_paste)[0]:
                        self._emit_data_sequence(sequence)

                self._pending_kitty_printable_codepoint = None
                self._buffer = self._buffer[start_index + len(BRACKETED_PASTE_START) :]
                self._paste_mode = True
                self._paste_buffer = self._buffer
                self._buffer = ""

                remaining = self._consume_paste_end()
                if remaining:
                    self.process(remaining)
                return

            sequences, self._buffer = _extract_complete_sequences(self._buffer)
            for sequence in sequences:
                self._emit_data_sequence(sequence)

            if self._buffer:
                self._schedule_timeout()

    def _consume_paste_end(self) -> str | None:
        """Finish paste mode if the end marker is buffered; return remaining input."""
        end_index = self._paste_buffer.find(BRACKETED_PASTE_END)
        if end_index == -1:
            return None

        pasted_content = self._paste_buffer[:end_index]
        remaining = self._paste_buffer[end_index + len(BRACKETED_PASTE_END) :]
        self._paste_mode = False
        self._paste_buffer = ""
        self._pending_kitty_printable_codepoint = None
        self._emit("paste", pasted_content)
        return remaining

    def _emit_data_sequence(self, sequence: str) -> None:
        raw_codepoint = ord(sequence) if len(sequence) == 1 else None
        if (
            raw_codepoint is not None
            and raw_codepoint == self._pending_kitty_printable_codepoint
        ):
            # Terminals that report a Kitty CSI-u key and then also send the raw
            # character must not have the character inserted twice.
            self._pending_kitty_printable_codepoint = None
            return

        self._pending_kitty_printable_codepoint = (
            _parse_unmodified_kitty_printable_codepoint(sequence)
        )
        self._emit("data", sequence)

    # -- timers ---------------------------------------------------------

    def _schedule_timeout(self) -> None:
        self._timeout_token += 1
        token = self._timeout_token
        delay = max(self._timeout_ms, 0.0) / 1000.0
        # ponytail: one timer thread per buffered chunk; a shared scheduler can
        # replace it if partial-sequence churn ever matters.
        timer = threading.Timer(delay, self._on_timeout, args=(token,))
        timer.daemon = True
        self._timeout = timer
        timer.start()

    def _cancel_timeout(self) -> None:
        if self._timeout is not None:
            self._timeout.cancel()
            self._timeout = None
        self._timeout_token += 1

    def _on_timeout(self, token: int) -> None:
        with self._lock:
            if token != self._timeout_token:
                return
            self._timeout = None
            self._timeout_token += 1
            for sequence in self._flush_locked():
                self._emit_data_sequence(sequence)

    # -- public API -----------------------------------------------------

    def flush(self) -> list[str]:
        """Emit and return any buffered incomplete data."""
        with self._lock:
            self._cancel_timeout()
            return self._flush_locked()

    def _flush_locked(self) -> list[str]:
        if not self._buffer:
            return []
        sequences = [self._buffer]
        self._buffer = ""
        self._pending_kitty_printable_codepoint = None
        return sequences

    def clear(self) -> None:
        """Drop buffered state without emitting."""
        with self._lock:
            self._cancel_timeout()
            self._buffer = ""
            self._paste_mode = False
            self._paste_buffer = ""
            self._pending_kitty_printable_codepoint = None

    def get_buffer(self) -> str:
        """Return the currently buffered (incomplete) input."""
        with self._lock:
            return self._buffer

    def destroy(self) -> None:
        """Release timers and buffered state."""
        self.clear()


def _decode_input(data: str | bytes | bytearray) -> str:
    """Normalize input to text, mirroring Buffer/string handling upstream."""
    if isinstance(data, (bytes, bytearray)):
        raw = bytes(data)
        # High-byte conversion for compatibility with legacy parseKeypress:
        # a single byte > 127 is treated as ESC + (byte - 128).
        if len(raw) == 1 and raw[0] > 127:
            return ESC + chr(raw[0] - 128)
        return raw.decode("utf-8", "replace")
    return data

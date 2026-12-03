"""."""

import threading
from collections.abc import Callable, Iterator

import pytest

from ui.tui.input.buffer import StdinBuffer, StdinBufferOptions

# Long enough that tests asserting "not emitted yet" cannot race the flush timer.
_LONG_TIMEOUT_MS = 60_000
# Short delay for the tests that exercise the flush timer.
_SHORT_TIMEOUT_MS = 1


class Harness:
    """Buffer plus recorded ``data``/``paste`` events."""

    def __init__(self, timeout: float = _LONG_TIMEOUT_MS) -> None:
        self.buffer = StdinBuffer(StdinBufferOptions(timeout=timeout))
        self.data: list[str] = []
        self.paste: list[str] = []
        self.data_event = threading.Event()
        self.paste_event = threading.Event()
        self.buffer.on("data", self._on_data)
        self.buffer.on("paste", self._on_paste)

    def _on_data(self, sequence: str) -> None:
        self.data.append(sequence)
        self.data_event.set()

    def _on_paste(self, content: str) -> None:
        self.paste.append(content)
        self.paste_event.set()

    @property
    def buffered_text(self) -> str:
        return self.buffer._buffer

    def process(self, data: str | bytes) -> None:
        self.buffer.process(data)


@pytest.fixture
def make_buffer() -> Iterator[Callable[[float], Harness]]:
    created: list[Harness] = []

    def factory(timeout: float = _LONG_TIMEOUT_MS) -> Harness:
        harness = Harness(timeout)
        created.append(harness)
        return harness

    yield factory
    for harness in created:
        harness.buffer.destroy()


def _wait(event: threading.Event) -> None:
    assert event.wait(2.0), "expected a buffered sequence to be emitted"


def _process_all(harness: Harness, *chunks: str) -> None:
    for chunk in chunks:
        harness.process(chunk)


# ---------------------------------------------------------------------------
# Regular characters
# ---------------------------------------------------------------------------


def test_passes_through_regular_characters_immediately(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("a")
    assert buffer.data == ["a"]


def test_passes_through_multiple_regular_characters(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("abc")
    assert buffer.data == ["a", "b", "c"]


def test_handles_unicode_characters(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("hello 世界")
    assert buffer.data == ["h", "e", "l", "l", "o", " ", "世", "界"]


# ---------------------------------------------------------------------------
# Complete escape sequences
# ---------------------------------------------------------------------------


def test_passes_through_complete_sgr_mouse_sequence(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    mouse_seq = "\x1b[<35;20;5m"
    buffer.process(mouse_seq)
    assert buffer.data == [mouse_seq]


def test_passes_through_complete_arrow_key_sequence(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[A")
    assert buffer.data == ["\x1b[A"]


def test_passes_through_complete_function_key_sequence(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[11~")
    assert buffer.data == ["\x1b[11~"]


def test_passes_through_meta_key_sequences(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("\x1ba")
    assert buffer.data == ["\x1ba"]


def test_passes_through_ss3_sequences(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("\x1bOA")
    assert buffer.data == ["\x1bOA"]


# ---------------------------------------------------------------------------
# Partial escape sequences
# ---------------------------------------------------------------------------


def test_buffers_incomplete_sgr_mouse_sequence(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b")
    assert buffer.data == []
    assert buffer.buffered_text == "\x1b"

    buffer.process("[<35")
    assert buffer.data == []
    assert buffer.buffered_text == "\x1b[<35"

    buffer.process(";20;5m")
    assert buffer.data == ["\x1b[<35;20;5m"]
    assert buffer.buffered_text == ""


def test_buffers_incomplete_csi_sequence(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[")
    assert buffer.data == []

    buffer.process("1;")
    assert buffer.data == []

    buffer.process("5H")
    assert buffer.data == ["\x1b[1;5H"]


def test_buffers_sequence_split_across_many_chunks(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    _process_all(buffer, "\x1b", "[", "<", "3", "5", ";", "2", "0", ";", "5", "m")
    assert buffer.data == ["\x1b[<35;20;5m"]


def test_flushes_incomplete_sequence_after_timeout(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer(timeout=_SHORT_TIMEOUT_MS)
    buffer.process("\x1b[<35")

    _wait(buffer.data_event)
    assert buffer.data == ["\x1b[<35"]


# ---------------------------------------------------------------------------
# Mixed content
# ---------------------------------------------------------------------------


def test_handles_characters_followed_by_escape_sequence(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("abc\x1b[A")
    assert buffer.data == ["a", "b", "c", "\x1b[A"]


def test_handles_escape_sequence_followed_by_characters(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[Aabc")
    assert buffer.data == ["\x1b[A", "a", "b", "c"]


def test_handles_multiple_complete_sequences(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[A\x1b[B\x1b[C")
    assert buffer.data == ["\x1b[A", "\x1b[B", "\x1b[C"]


def test_handles_partial_sequence_with_preceding_characters(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("abc\x1b[<35")
    assert buffer.data == ["a", "b", "c"]
    assert buffer.buffered_text == "\x1b[<35"

    buffer.process(";20;5m")
    assert buffer.data == ["a", "b", "c", "\x1b[<35;20;5m"]


# ---------------------------------------------------------------------------
# Kitty keyboard protocol
# ---------------------------------------------------------------------------


def test_handles_kitty_csi_u_press_events(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[97u")
    assert buffer.data == ["\x1b[97u"]


def test_handles_kitty_csi_u_release_events(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[97;1:3u")
    assert buffer.data == ["\x1b[97;1:3u"]


def test_handles_batched_kitty_press_and_release(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[97u\x1b[97;1:3u")
    assert buffer.data == ["\x1b[97u", "\x1b[97;1:3u"]


def test_handles_multiple_batched_kitty_events(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[97u\x1b[97;1:3u\x1b[98u\x1b[98;1:3u")
    assert buffer.data == ["\x1b[97u", "\x1b[97;1:3u", "\x1b[98u", "\x1b[98;1:3u"]


def test_handles_kitty_arrow_keys_with_event_type(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[1;1:1A")
    assert buffer.data == ["\x1b[1;1:1A"]


def test_handles_kitty_functional_keys_with_event_type(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[3;1:3~")
    assert buffer.data == ["\x1b[3;1:3~"]


def test_splits_esc_esc_csi_into_standalone_escape(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b\x1b[27;129:3u")
    assert buffer.data == ["\x1b", "\x1b[27;129:3u"]


def test_splits_esc_esc_csi_without_num_lock(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b\x1b[27;1:3u")
    assert buffer.data == ["\x1b", "\x1b[27;1:3u"]


def test_keeps_esc_esc_as_single_sequence_when_not_followed_by_escape(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b\x1b")
    assert buffer.data == ["\x1b\x1b"]


def test_handles_plain_characters_mixed_with_kitty_sequences(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("a\x1b[97;1:3u")
    assert buffer.data == ["a", "\x1b[97;1:3u"]


def test_drops_raw_duplicate_character_after_kitty_printable(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[224uà")
    assert buffer.data == ["\x1b[224u"]


def test_drops_raw_duplicate_character_across_chunks(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[64u")
    buffer.process("@")
    assert buffer.data == ["\x1b[64u"]


def test_keeps_non_matching_plain_character_after_kitty_printable(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[97ub")
    assert buffer.data == ["\x1b[97u", "b"]


def test_keeps_raw_character_after_modified_kitty_printable(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[64;3u@")
    assert buffer.data == ["\x1b[64;3u", "@"]


def test_handles_rapid_typing_simulation_with_kitty_protocol(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[104u\x1b[104;1:3u\x1b[105u\x1b[105;1:3u")
    assert buffer.data == ["\x1b[104u", "\x1b[104;1:3u", "\x1b[105u", "\x1b[105;1:3u"]


# ---------------------------------------------------------------------------
# Mouse events
# ---------------------------------------------------------------------------


def test_handles_mouse_press_event(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[<0;10;5M")
    assert buffer.data == ["\x1b[<0;10;5M"]


def test_handles_mouse_release_event(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[<0;10;5m")
    assert buffer.data == ["\x1b[<0;10;5m"]


def test_handles_mouse_move_event(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[<35;20;5m")
    assert buffer.data == ["\x1b[<35;20;5m"]


def test_handles_split_mouse_events(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    _process_all(buffer, "\x1b[<3", "5;1", "5;", "10m")
    assert buffer.data == ["\x1b[<35;15;10m"]


def test_handles_multiple_mouse_events(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[<35;1;1m\x1b[<35;2;2m\x1b[<35;3;3m")
    assert buffer.data == ["\x1b[<35;1;1m", "\x1b[<35;2;2m", "\x1b[<35;3;3m"]


def test_handles_old_style_mouse_sequence(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[M abc")
    assert buffer.data == ["\x1b[M ab", "c"]


def test_buffers_incomplete_old_style_mouse_sequence(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[M")
    assert buffer.buffered_text == "\x1b[M"

    buffer.process(" a")
    assert buffer.buffered_text == "\x1b[M a"

    buffer.process("b")
    assert buffer.data == ["\x1b[M ab"]


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


def test_handles_empty_input(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("")
    assert buffer.data == [""]


def test_handles_lone_escape_with_timeout(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer(timeout=_SHORT_TIMEOUT_MS)
    buffer.process("\x1b")

    _wait(buffer.data_event)
    assert buffer.data == ["\x1b"]


def test_handles_lone_escape_with_explicit_flush(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b")
    assert buffer.data == []

    assert buffer.buffer.flush() == ["\x1b"]


def test_handles_bytes_input(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process(b"\x1b[A")
    assert buffer.data == ["\x1b[A"]


def test_converts_single_high_byte_to_meta_sequence(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process(bytes([200]))
    assert buffer.data == ["\x1bH"]


def test_handles_very_long_sequences(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    long_seq = "\x1b[" + "1;" * 50 + "H"
    buffer.process(long_seq)
    assert buffer.data == [long_seq]


# ---------------------------------------------------------------------------
# Flush
# ---------------------------------------------------------------------------


def test_flushes_incomplete_sequences(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[<35")
    assert buffer.buffer.flush() == ["\x1b[<35"]
    assert buffer.buffered_text == ""


def test_flush_returns_empty_when_nothing_buffered(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    assert buffer.buffer.flush() == []


def test_emits_flushed_data_via_timeout(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer(timeout=_SHORT_TIMEOUT_MS)
    buffer.process("\x1b[<35")

    _wait(buffer.data_event)
    assert buffer.data == ["\x1b[<35"]


# ---------------------------------------------------------------------------
# Clear
# ---------------------------------------------------------------------------


def test_clears_buffered_content_without_emitting(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[<35")
    assert buffer.buffered_text == "\x1b[<35"

    buffer.buffer.clear()
    assert buffer.buffered_text == ""
    assert buffer.data == []


# ---------------------------------------------------------------------------
# Bracketed paste
# ---------------------------------------------------------------------------


def test_emits_paste_event_for_complete_bracketed_paste(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[200~hello world\x1b[201~")
    assert buffer.paste == ["hello world"]
    assert buffer.data == []


def test_handles_paste_arriving_in_chunks(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[200~")
    assert buffer.paste == []

    buffer.process("hello ")
    assert buffer.paste == []

    buffer.process("world\x1b[201~")
    assert buffer.paste == ["hello world"]
    assert buffer.data == []


def test_handles_paste_with_input_before_and_after(
    make_buffer: Callable[[], Harness],
) -> None:
    buffer = make_buffer()
    buffer.process("a")
    buffer.process("\x1b[200~pasted\x1b[201~")
    buffer.process("b")

    assert buffer.data == ["a", "b"]
    assert buffer.paste == ["pasted"]


def test_handles_paste_with_newlines(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[200~line1\nline2\nline3\x1b[201~")
    assert buffer.paste == ["line1\nline2\nline3"]
    assert buffer.data == []


def test_handles_paste_with_unicode(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[200~Hello 世界 🎉\x1b[201~")
    assert buffer.paste == ["Hello 世界 🎉"]
    assert buffer.data == []


# ---------------------------------------------------------------------------
# Destroy
# ---------------------------------------------------------------------------


def test_clears_buffer_on_destroy(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer()
    buffer.process("\x1b[<35")
    assert buffer.buffered_text == "\x1b[<35"

    buffer.buffer.destroy()
    assert buffer.buffered_text == ""


def test_clears_pending_timeout_on_destroy(make_buffer: Callable[[], Harness]) -> None:
    buffer = make_buffer(timeout=100)
    buffer.process("\x1b[<35")
    buffer.buffer.destroy()

    # Longer than the timeout: nothing may be emitted.
    assert buffer.data_event.wait(0.2) is False
    assert buffer.data == []

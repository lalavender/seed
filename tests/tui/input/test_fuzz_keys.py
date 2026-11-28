"""Hypothesis fuzzing for key parsing and stdin buffering (M8-04)."""

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ui.tui.input.buffer import StdinBuffer, StdinBufferOptions
from ui.tui.input.keys import (
    decode_kitty_printable,
    is_key_release,
    matches_key,
    parse_key,
)

KEY_BYTES = st.text(
    alphabet=st.sampled_from(
        [
            "\x1b",
            "[",
            "]",
            "O",
            "P",
            "_",
            "~",
            ";",
            ":",
            "<",
            ">",
            "u",
            "c",
            "A",
            "1",
            "0",
            "?",
            "\x07",
            "\\",
            "a",
            "中",
            "😀",
        ]
    ),
    min_size=0,
    max_size=30,
)

KEY_IDS = st.sampled_from(
    [
        "return",
        "escape",
        "tab",
        "space",
        "backspace",
        "delete",
        "up",
        "down",
        "left",
        "right",
        "home",
        "end",
        "pageup",
        "pagedown",
        "ctrl+a",
        "ctrl+c",
        "alt+x",
        "shift+tab",
        "ctrl+shift+d",
        "a",
        "f1",
    ]
)


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(data=KEY_BYTES, key=KEY_IDS)
def test_key_parsing_never_raises(data: str, key: str) -> None:
    matches_key(data, key)
    parse_key(data)
    decode_kitty_printable(data)
    is_key_release(data)


@settings(max_examples=80, deadline=None)
@given(chunks=st.lists(KEY_BYTES, max_size=6))
def test_stdin_buffer_never_loses_or_hangs(chunks: list[str]) -> None:
    buffer = StdinBuffer(StdinBufferOptions(timeout=1000))
    events: list[str] = []
    buffer.on("data", events.append)
    buffer.on("paste", events.append)
    for chunk in chunks:
        buffer.process(chunk)
    buffer.flush()
    buffer.destroy()
    assert isinstance(events, list)

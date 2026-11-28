"""Hypothesis fuzzing for the text pipeline (M8-04)."""

from hypothesis import given, settings
from hypothesis import strategies as st

from ui.tui.text.ansi import strip_ansi
from ui.tui.text.slice import slice_by_column, truncate_to_width
from ui.tui.text.width import visible_width
from ui.tui.text.wrap import wrap_text_with_ansi

TEXT_ALPHABET = st.text(
    alphabet=st.characters(
        categories=("Lu", "Ll", "Nd", "Mn", "Mc", "So", "Lo", "Co"),
        include_characters="\t\n\u0e33\u0eb3\u200d\ufe0f",
    ),
    min_size=0,
    max_size=40,
) | st.sampled_from(["日本語テキスト", "👨‍👩‍👧‍👦", "🇨🇳", "e\u0301", "กำ", "a\tb", ""])

ANSI_FRAGMENTS = st.sampled_from(
    [
        "",
        "\x1b[31m",
        "\x1b[0m",
        "\x1b[1;4m",
        "\x1b]8;;https://example.com\x07",
        "\x1b]8;;\x07",
        "\x1b]8;;https://example.com\x1b\\",
        "\x1b[38;2;1;2;3m",
        "\x1b[7m",
    ]
)

ANSI_TEXT = st.lists(st.tuples(ANSI_FRAGMENTS, TEXT_ALPHABET), max_size=8).map(
    lambda parts: "".join(prefix + text for prefix, text in parts)
)


@settings(max_examples=100, deadline=None)
@given(text=TEXT_ALPHABET, width=st.integers(min_value=1, max_value=60))
def test_wrap_respects_width(text: str, width: int) -> None:
    lines = wrap_text_with_ansi(text, width)
    assert lines
    for line in lines:
        # A single grapheme/tab that is wider than the viewport cannot be split.
        assert visible_width(line) <= max(width, 3)


@settings(max_examples=80, deadline=None)
@given(text=ANSI_TEXT, width=st.integers(min_value=1, max_value=60))
def test_wrap_ansi_respects_width(text: str, width: int) -> None:
    for line in wrap_text_with_ansi(text, width):
        assert visible_width(line) <= max(width, 3)


@settings(max_examples=100, deadline=None)
@given(
    text=TEXT_ALPHABET,
    max_width=st.integers(min_value=1, max_value=40),
    pad=st.booleans(),
)
def test_truncate_respects_max_width(text: str, max_width: int, pad: bool) -> None:
    result = truncate_to_width(text, max_width, "...", pad)
    assert visible_width(result) <= max_width
    if pad:
        assert visible_width(result) == max_width


@settings(max_examples=80, deadline=None)
@given(
    text=ANSI_TEXT,
    start=st.integers(min_value=0, max_value=40),
    length=st.integers(min_value=0, max_value=30),
)
def test_slice_respects_length(text: str, start: int, length: int) -> None:
    assert visible_width(slice_by_column(text, start, length, True)) <= length


@settings(max_examples=80, deadline=None)
@given(text=ANSI_TEXT)
def test_strip_ansi_never_grows_text(text: str) -> None:
    stripped = strip_ansi(text)
    assert len(stripped) <= len(text)


@settings(max_examples=50, deadline=None)
@given(width=st.integers(min_value=1, max_value=20))
def test_wide_grapheme_does_not_hang(width: int) -> None:
    lines = wrap_text_with_ansi("日本語テキスト", width)
    assert lines
    assert all(visible_width(line) <= max(width, 2) for line in lines)

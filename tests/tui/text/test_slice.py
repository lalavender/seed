from ui.tui.text.slice import (
    extract_segments,
    slice_by_column,
    slice_with_width,
    truncate_to_width,
)
from ui.tui.text.width import visible_width


def test_truncate_plain_ascii():
    assert truncate_to_width("Hello World", 8) == "Hello\x1b[0m...\x1b[0m"


def test_truncate_short_returns_original():
    assert truncate_to_width("abc", 10) == "abc"


def test_truncate_pads_when_requested():
    assert truncate_to_width("abc", 5, pad=True) == "abc  "


def test_truncate_max_width_zero():
    assert truncate_to_width("abc", 0) == ""


def test_truncate_empty():
    assert truncate_to_width("", 5) == ""
    assert truncate_to_width("", 5, pad=True) == "     "


def test_truncate_wide_ellipsis_clipped():
    assert truncate_to_width("abcdef", 1, "🙂") == ""
    assert truncate_to_width("abcdef", 2, "🙂") == "\x1b[0m🙂\x1b[0m"


def test_truncate_returns_original_when_it_fits_even_if_ellipsis_is_wide():
    assert truncate_to_width("a", 2, "🙂") == "a"
    assert truncate_to_width("界", 2, "🙂") == "界"


def test_truncate_pads_wide_result():
    truncated = truncate_to_width("🙂界🙂界🙂界", 8, "…", True)
    assert visible_width(truncated) == 8


def test_truncate_adds_reset_without_ellipsis():
    truncated = truncate_to_width("\x1b[31m" + "hello" * 100, 10, "")
    assert visible_width(truncated) <= 10
    assert truncated.endswith("\x1b[0m")


def test_truncate_keeps_contiguous_prefix():
    truncated = truncate_to_width("🙂\t界 \x1b_abc\x07", 7, "…", True)
    assert truncated == "🙂\t\x1b[0m…\x1b[0m "


def test_truncate_preserves_ansi():
    text = "\x1b[31m" + "hello " * 1000 + "\x1b[0m"
    truncated = truncate_to_width(text, 20, "…")
    assert visible_width(truncated) <= 20
    assert "\x1b[31m" in truncated
    assert truncated.endswith("\x1b[0m…\x1b[0m")


def test_truncate_malformed_prefix_does_not_hang():
    text = "abc\x1bnot-ansi " + "🙂" * 1000
    truncated = truncate_to_width(text, 20, "…")
    assert visible_width(truncated) <= 20


def test_slice_by_column_plain():
    assert slice_by_column("abcdef", 1, 3) == "bcd"


def test_slice_by_column_wide_char():
    assert slice_by_column("a中b", 1, 2) == "中"


def test_slice_by_column_wide_char_strict():
    assert slice_by_column("a中b", 1, 1, True) == ""


def test_slice_by_column_ansi():
    assert slice_by_column("\x1b[31mabc\x1b[0m", 1, 2) == "\x1b[31mbc"


def test_slice_with_width_returns_width():
    result = slice_with_width("a中b", 1, 2)
    assert result.text == "中"
    assert result.width == 2


def test_extract_segments_plain():
    result = extract_segments("abcdef", 2, 4, 2)
    assert result.before == "ab"
    assert result.before_width == 2
    assert result.after == "ef"
    assert result.after_width == 2


def test_extract_segments_inherits_style():
    result = extract_segments("\x1b[31mabcdef\x1b[0m", 2, 4, 2)
    assert result.before == "\x1b[31mab"
    assert result.after == "\x1b[31mef"


def test_extract_segments_wide_before_boundary():
    result = extract_segments("a中b", 2, 3, 1)
    assert result.before == "a"
    assert result.before_width == 1
    assert result.after == "b"
    assert result.after_width == 1

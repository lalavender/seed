from ui.tui.text.width import visible_width
from ui.tui.text.wrap import apply_background_to_line, wrap_text_with_ansi


def test_empty():
    assert wrap_text_with_ansi("", 10) == [""]


def test_short_returns_original():
    assert wrap_text_with_ansi("hello", 10) == ["hello"]


def test_plain_wrap_stays_within_width():
    lines = wrap_text_with_ansi("hello world this is a test", 10)
    assert len(lines) > 1
    for line in lines:
        assert visible_width(line) <= 10


def test_wrap_does_not_start_with_whitespace():
    lines = wrap_text_with_ansi("hello     world", 6)
    assert all(not line.startswith(" ") for line in lines)


def test_long_word_breaks():
    lines = wrap_text_with_ansi("abcdefghijklmnopqrstuvwxyz", 5)
    assert lines == ["abcde", "fghij", "klmno", "pqrst", "uvwxy", "z"]


def test_cjk_break_after_latin():
    text = "This is an example 中文汉字测试段落内容中文汉字测试段落内容."
    lines = wrap_text_with_ansi(text, 40)
    assert lines == ["This is an example 中文汉字测试段落内容", "中文汉字测试段落内容."]
    for line in lines:
        assert visible_width(line) <= 40


def test_preserves_color_across_wrap():
    red = "\x1b[31m"
    reset = "\x1b[0m"
    text = f"{red}hello world this is red{reset}"
    lines = wrap_text_with_ansi(text, 10)
    for line in lines[1:]:
        assert line.startswith(red)
    for line in lines[:-1]:
        assert not line.endswith(reset)


def test_preserves_cjk_color():
    red = "\x1b[31m"
    reset = "\x1b[0m"
    text = f"{red}This is an example 中文汉字测试段落内容中文汉字测试段落内容.{reset}"
    lines = wrap_text_with_ansi(text, 40)
    assert lines == [
        f"{red}This is an example 中文汉字测试段落内容",
        f"{red}中文汉字测试段落内容.{reset}",
    ]


def test_keeps_trailing_whitespace_within_width():
    lines = wrap_text_with_ansi("  ", 1)
    assert visible_width(lines[0]) <= 1


def test_newline_splits_and_carries_style():
    red = "\x1b[31m"
    reset = "\x1b[0m"
    lines = wrap_text_with_ansi(f"{red}one\ntwo{reset}", 10)
    assert lines == [f"{red}one", f"{red}two{reset}"]


def test_osc8_reopens_on_continuation():
    url = "https://example.com"
    inputText = f"\x1b]8;;{url}\x1b\\0123456789\x1b]8;;\x1b\\"
    lines = wrap_text_with_ansi(inputText, 6)
    assert len(lines) > 1
    for line in lines:
        stripped = line.replace(f"\x1b]8;;{url}\x1b\\", "").replace(
            "\x1b]8;;\x1b\\", ""
        )
        if stripped.strip():
            assert f"\x1b]8;;{url}\x1b\\" in line
    for line in lines[:-1]:
        if f"\x1b]8;;{url}\x1b\\" in line:
            assert line.endswith("\x1b]8;;\x1b\\")


def test_osc8_bel_terminator_preserved():
    url = "https://example.com/oauth/" + "a" * 32
    inputText = f"\x1b]8;;{url}\x07{url}\x1b]8;;\x07"
    lines = wrap_text_with_ansi(inputText, 20)
    assert len(lines) > 1
    for line in lines:
        assert f"\x1b]8;;{url}\x07" in line
        assert f"\x1b]8;;{url}\x1b\\" not in line
    for line in lines[:-1]:
        assert line.endswith("\x1b]8;;\x07")


def test_apply_background_pads():
    lines = apply_background_to_line("abc", 5, lambda text: f"[{text}]")
    assert lines == "[abc  ]"

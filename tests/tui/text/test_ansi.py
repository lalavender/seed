from ui.tui.text.ansi import extract_ansi_code, normalize_terminal_output, strip_ansi


def test_extract_csi_sgr():
    result = extract_ansi_code("\x1b[31mred", 0)
    assert result is not None
    assert result.code == "\x1b[31m"
    assert result.length == 5


def test_extract_csi_erase_line():
    result = extract_ansi_code("\x1b[2K", 0)
    assert result is not None
    assert result.code == "\x1b[2K"
    assert result.length == 4


def test_extract_osc_bel():
    result = extract_ansi_code("\x1b]8;;https://example.com\x07text", 0)
    assert result is not None
    assert result.code == "\x1b]8;;https://example.com\x07"
    assert result.length == len(result.code)


def test_extract_osc_st():
    result = extract_ansi_code("\x1b]133;A\x1b\\text", 0)
    assert result is not None
    assert result.code == "\x1b]133;A\x1b\\"
    assert result.length == len(result.code)


def test_extract_apc_cursor_marker():
    result = extract_ansi_code("\x1b_pi:c\x07text", 0)
    assert result is not None
    assert result.code == "\x1b_pi:c\x07"
    assert result.length == len(result.code)


def test_extract_incomplete_returns_none():
    assert extract_ansi_code("\x1b[31", 0) is None
    assert extract_ansi_code("\x1b]8;;url", 0) is None
    assert extract_ansi_code("\x1b_pi:c", 0) is None


def test_extract_non_escape_returns_none():
    assert extract_ansi_code("abc", 0) is None


def test_strip_csi():
    assert strip_ansi("\x1b[31mhello\x1b[0m") == "hello"


def test_strip_osc_and_apc():
    text = "\x1b]133;A\x07hello\x1b]133;B\x07\x1b_pi:c\x07"
    assert strip_ansi(text) == "hello"


def test_strip_malformed_prefix_is_preserved():
    assert strip_ansi("abc\x1bnot-ansi") == "abc\x1bnot-ansi"


def test_cursor_visibility_not_treated_as_style_sequence():
    # Mirrors upstream extractAnsiCode: only CSI ending in m/G/K/H/J is recognized.
    assert extract_ansi_code("\x1b[?25l", 0) is None


def test_normalize_thai_am():
    assert normalize_terminal_output("ำ") == "ํา"


def test_normalize_lao_am():
    assert normalize_terminal_output("ຳ") == "ໍາ"


def test_normalize_is_noop_for_other_text():
    assert normalize_terminal_output("abc 中") == "abc 中"

from ui.tui.text.width import grapheme_width, visible_width


def test_ascii_width():
    assert grapheme_width("a") == 1


def test_cjk_width():
    assert grapheme_width("中") == 2


def test_emoji_width():
    assert grapheme_width("😀") == 2


def test_emoji_with_vs16():
    assert grapheme_width("☺️") == 2


def test_text_presentation():
    assert grapheme_width("☺") == 1


def test_regional_indicator_single():
    assert grapheme_width("🇨") == 2


def test_tab_width():
    assert grapheme_width("\t") == 3


def test_combining_is_zero():
    assert grapheme_width("\u0301") == 0


def test_visible_width_ignores_ansi():
    assert visible_width("\x1b[31mhello\x1b[0m") == 5


def test_visible_width_tab():
    assert visible_width("a\tb") == 5


def test_visible_width_empty():
    assert visible_width("") == 0


def test_visible_width_counts_cjk_and_emoji():
    assert visible_width("中😀") == 4


def test_visible_width_ignores_osc_133():
    assert visible_width("\x1b]133;A\x07hello\x1b]133;B\x07") == 5


def test_visible_width_ignores_osc_133_st():
    assert visible_width("\x1b]133;A\x1b\\hello\x1b]133;B\x1b\\") == 5


def test_visible_width_tabs_and_ansi():
    assert visible_width("\t\x1b[31m界\x1b[0m") == 5


def test_visible_width_thai_lao_am():
    assert visible_width("ำ") == 1
    assert visible_width("ຳ") == 1
    assert visible_width("กำ") == 2
    assert visible_width("ກຳ") == 2


def test_visible_width_iso_regional_indicators():
    assert visible_width("🇨") == 2
    assert visible_width("🇨🇳") == 2

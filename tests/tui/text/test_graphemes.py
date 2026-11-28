from ui.tui.text.graphemes import graphemes


def test_ascii():
    assert graphemes("abc") == ["a", "b", "c"]


def test_combining_mark():
    assert graphemes("e\u0301") == ["e\u0301"]


def test_zwj_family():
    assert graphemes("👨‍👩‍👧‍👦") == ["👨‍👩‍👧‍👦"]


def test_regional_indicator_pair():
    assert graphemes("🇨🇳") == ["🇨🇳"]


def test_emoji_presentation_selector():
    assert graphemes("☺️") == ["☺️"]


def test_thai_am_cluster():
    assert graphemes("กำ") == ["กำ"]

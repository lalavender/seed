"""Tests for basic components ported from ``test/text``-style upstream cases."""

from ui.tui.components.box import Box
from ui.tui.components.spacer import Spacer
from ui.tui.components.text import Text
from ui.tui.components.truncated_text import TruncatedText
from ui.tui.text.width import visible_width


def test_text_wraps_and_pads():
    text = Text("hello world", padding_x=1, padding_y=1)
    lines = text.render(10)
    assert lines[0] == " " * 10
    assert lines[1].startswith(" hello")
    assert all(visible_width(line) == 10 for line in lines)
    assert lines[-1] == " " * 10


def test_text_empty_renders_nothing():
    assert Text("").render(20) == []
    assert Text("   \n ").render(20) == []


def test_text_cache_invalidated_by_set_text():
    text = Text("one", padding_x=0, padding_y=0)
    assert text.render(10) == ["one       "]
    text.set_text("two")
    assert text.render(10) == ["two       "]


def test_text_background_applied():
    text = Text("x", padding_x=0, padding_y=0, custom_bg_fn=lambda s: f"[{s}]")
    assert text.render(3) == ["[x  ]"]


def test_box_pads_children():
    box = Box(padding_x=1, padding_y=1)
    box.add_child(Text("hi", padding_x=0, padding_y=0))
    lines = box.render(10)
    assert len(lines) == 3
    assert lines[0] == " " * 10
    assert lines[1] == " hi       "
    assert lines[2] == " " * 10


def test_box_caches_by_width():
    box = Box(padding_x=0, padding_y=0)
    box.add_child(Text("hi", padding_x=0, padding_y=0))
    assert box.render(10) == ["hi        "]
    assert box.render(5) == ["hi   "]


def test_spacer():
    assert Spacer(3).render(80) == ["", "", ""]
    spacer = Spacer()
    spacer.set_lines(0)
    assert spacer.render(80) == []


def test_truncated_text_single_line_and_padding():
    component = TruncatedText("first\nsecond", padding_x=1, padding_y=1)
    lines = component.render(10)
    assert lines[0] == " " * 10
    assert lines[1] == " first    "
    assert lines[2] == " " * 10


def test_truncated_text_truncates_wide_chars():
    lines = TruncatedText("日本語テキスト").render(7)
    assert visible_width(lines[0]) == 7
    from ui.tui.text.ansi import strip_ansi

    assert strip_ansi(lines[0]).endswith("...")


def test_container_renders_children_in_order():
    from ui.tui.container import Container

    container = Container()
    container.add_child(Text("a", 0, 0))
    container.add_child(Spacer(1))
    assert container.render(3) == ["a  ", ""]

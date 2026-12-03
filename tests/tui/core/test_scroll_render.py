"""Viewport scrolling and styled-line rendering."""

from ui.tui.terminals.virtual import VirtualTerminal
from ui.tui.text.ansi import strip_ansi
from ui.tui.tui import TUI, OverlayOptions


class Lines:
    def __init__(self, lines: list[str]) -> None:
        self.lines = lines

    def render(self, width: int) -> list[str]:
        return self.lines

    def invalidate(self) -> None:
        pass


def viewport(terminal: VirtualTerminal) -> list[str]:
    return [line.rstrip() for line in terminal.get_viewport()]


def test_tall_content_scrolls_to_bottom():
    terminal = VirtualTerminal(10, 3)
    tui = TUI(terminal)
    tui.add_child(Lines([f"L{index}" for index in range(10)]))
    tui.do_render()
    assert viewport(terminal) == ["L7", "L8", "L9"]


def test_append_scrolls_and_keeps_viewport():
    terminal = VirtualTerminal(10, 3)
    tui = TUI(terminal)
    component = Lines([f"L{index}" for index in range(3)])
    tui.add_child(component)
    tui.do_render()
    component.lines = [f"L{index}" for index in range(6)]
    tui.do_render()
    assert viewport(terminal) == ["L3", "L4", "L5"]


def test_change_above_viewport_forces_full_redraw():
    terminal = VirtualTerminal(10, 3)
    tui = TUI(terminal)
    component = Lines([f"L{index}" for index in range(10)])
    tui.add_child(component)
    tui.do_render()
    redraws = tui.full_redraw_count
    component.lines[0] = "CHANGED"
    tui.do_render()
    assert tui.full_redraw_count > redraws
    assert viewport(terminal)[-1] == "L9"


def test_styled_line_preserved():
    terminal = VirtualTerminal(20, 3)
    tui = TUI(terminal)
    tui.add_child(Lines(["\x1b[31mred\x1b[0m"]))
    tui.do_render()
    assert "\x1b[31mred\x1b[0m" in terminal.output
    assert strip_ansi(viewport(terminal)[0]) == "red"


def test_overlay_preserves_base_style_and_applies_resets():
    terminal = VirtualTerminal(20, 3)
    tui = TUI(terminal)
    tui.add_child(Lines(["\x1b[34m0123456789\x1b[0m"]))
    tui.show_overlay(
        Lines(["XX"]), OverlayOptions(width=2, row=0, col=4, non_capturing=True)
    )
    tui.do_render()
    line = viewport(terminal)[0]
    assert strip_ansi(line) == "0123XX6789"
    assert "\x1b[34m" in terminal.output


def test_overlay_cjk_boundary_does_not_corrupt_base():
    terminal = VirtualTerminal(12, 3)
    tui = TUI(terminal)
    tui.add_child(Lines(["日本語テキスト"]))
    tui.show_overlay(
        Lines(["AB"]), OverlayOptions(width=2, row=0, col=2, non_capturing=True)
    )
    tui.do_render()
    from ui.tui.text.width import visible_width

    assert visible_width(terminal.get_viewport()[0]) <= 12
    assert "AB" in terminal.get_viewport()[0]


def test_empty_content_stop_is_safe():
    terminal = VirtualTerminal(10, 3)
    tui = TUI(terminal)
    tui.do_render()
    tui.stop()

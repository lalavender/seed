"""Overlay tests."""

from ui.tui.terminals.virtual import VirtualTerminal
from ui.tui.text.ansi import strip_ansi
from ui.tui.text.width import visible_width
from ui.tui.tui import TUI, OverlayMargin, OverlayOptions


class DemoComponent:
    def __init__(self, lines: list[str] | None = None) -> None:
        self.lines = lines or []
        self.focused = False

    def render(self, width: int) -> list[str]:
        return self.lines

    def invalidate(self) -> None:
        pass

    def set_focused(self, focused: bool) -> None:
        self.focused = focused

    def handle_input(self, data: str) -> None:
        pass


def make_tui(columns: int = 40, rows: int = 10) -> tuple[TUI, VirtualTerminal]:
    terminal = VirtualTerminal(columns, rows)
    return TUI(terminal), terminal


def test_default_overlay_layout_is_centered():
    tui, _ = make_tui(80, 24)
    width, row, col, max_height = tui.resolve_overlay_layout(
        OverlayOptions(), 6, 80, 24
    )
    assert width == 80
    assert row == (24 - 6) // 2
    assert col == 0
    assert max_height is None


def test_overlay_width_percentage_and_margins():
    tui, _ = make_tui(80, 24)
    options = OverlayOptions(
        width="50%", margin=OverlayMargin(top=2, right=2, bottom=2, left=2)
    )
    width, row, col, _ = tui.resolve_overlay_layout(options, 10, 80, 24)
    # Percentages are resolved against the terminal size, then clamped.
    assert width == 40
    assert row == 2 + (20 - 10) // 2
    assert col == 2 + (76 - 40) // 2


def test_overlay_min_max_and_offsets():
    tui, _ = make_tui(80, 24)
    options = OverlayOptions(
        width="10%", min_width=20, max_height=4, offset_x=1, offset_y=-1
    )
    width, row, col, max_height = tui.resolve_overlay_layout(options, 10, 80, 24)
    assert width == 20
    assert col == 30 + 1
    # maxHeight shrinks the effective overlay height before centering.
    assert row == (24 - 4) // 2 - 1
    assert max_height == 4


def test_overlay_anchor_positions():
    tui, _ = make_tui(80, 24)
    top_left = tui.resolve_overlay_layout(
        OverlayOptions(anchor="top-left", width=10), 4, 80, 24
    )
    assert (top_left[1], top_left[2]) == (0, 0)
    bottom_right = tui.resolve_overlay_layout(
        OverlayOptions(anchor="bottom-right", width=10), 4, 80, 24
    )
    assert (bottom_right[1], bottom_right[2]) == (20, 70)


def test_show_overlay_composites_and_focuses():
    tui, _ = make_tui(10, 4)
    base = DemoComponent(["base      ", "          ", "          ", "          "])
    tui.add_child(base)
    overlay = DemoComponent(["OV"])
    handle = tui.show_overlay(overlay, OverlayOptions(width=4, row=1, col=1))
    assert tui.focused_component is overlay
    assert handle.is_focused()
    assert tui.has_overlay()
    lines = tui.composite_overlays(list(base.lines), 10, 4)
    assert strip_ansi(lines[1]).startswith(" OV")


class ClickableComponent(DemoComponent):
    def __init__(self, lines: list[str] | None = None) -> None:
        super().__init__(lines)
        self.clicks: list[tuple[int, int, int]] = []

    def handle_click(self, x: int, y: int, width: int) -> bool:
        self.clicks.append((x, y, width))
        return True


def test_overlay_click_goes_to_overlay_not_underlying_content():
    tui, _ = make_tui(20, 10)
    base = ClickableComponent(["base-0", "base-1", "base-2"])
    overlay = ClickableComponent(["overlay"])
    tui.add_child(base)
    tui.show_overlay(overlay, OverlayOptions(width=10, row=2, col=3))
    tui.do_render()

    tui.handle_input("\x1b[<0;5;3M")  # x=4, y=2
    tui.handle_input("\x1b[<0;5;3M")

    assert base.clicks == []
    assert overlay.clicks == [(1, 0, 10)]


def test_overlay_is_hidden_from_compositing():
    tui, _ = make_tui(10, 4)
    tui.add_child(DemoComponent(["          "]))
    handle = tui.show_overlay(
        DemoComponent(["OV"]), OverlayOptions(width=4, row=0, col=0)
    )
    handle.set_hidden(True)
    assert not tui.has_overlay()
    assert tui.composite_overlays(["          "], 10, 4)[0].strip() == ""


def test_non_capturing_overlay_does_not_take_focus():
    tui, _ = make_tui(10, 5)
    base = DemoComponent(["          "])
    tui.add_child(base)
    tui.set_focus(base)
    tui.show_overlay(DemoComponent(["OV"]), OverlayOptions(non_capturing=True))
    assert tui.focused_component is base


def test_overlay_hide_restores_focus():
    tui, _ = make_tui(10, 5)
    base = DemoComponent(["          "])
    tui.add_child(base)
    tui.set_focus(base)
    handle = tui.show_overlay(DemoComponent(["OV"]))
    assert tui.focused_component is not base
    handle.hide()
    assert tui.focused_component is base
    assert not tui.overlay_stack


def test_overlay_visible_callback_controls_rendering():
    tui, _ = make_tui(10, 5)
    handle = tui.show_overlay(
        DemoComponent(["OV"]),
        OverlayOptions(visible=lambda width, height: width > 50),
    )
    assert not handle.is_hidden()
    assert not tui.has_overlay()
    columns, _ = tui.terminal_size()
    assert columns == 10


def test_cjk_boundary_overlay_truncates_without_split():
    tui, _ = make_tui(12, 4)
    base = DemoComponent(["日本語日本語"])
    tui.add_child(base)
    tui.show_overlay(DemoComponent(["あ"]), OverlayOptions(width=3, row=0, col=3))
    lines = tui.composite_overlays(list(base.lines), 12, 4)
    assert visible_width(lines[0]) <= 12


def test_overlay_max_height_slices_content():
    tui, _ = make_tui(10, 10)
    tui.add_child(DemoComponent([""] * 10))
    tui.show_overlay(
        DemoComponent(["1", "2", "3", "4"]),
        OverlayOptions(width=5, row=0, col=0, max_height=2),
    )
    lines = tui.composite_overlays([""] * 10, 10, 10)
    assert strip_ansi(lines[1]).strip().startswith("2")
    assert strip_ansi(lines[2]) == ""


def test_render_with_overlay_pads_viewport():
    tui, terminal = make_tui(10, 3)
    tui.add_child(DemoComponent(["base"]))
    tui.show_overlay(DemoComponent(["O"]), OverlayOptions(width=2, row=0, col=0))
    tui.do_render()
    assert "O" in terminal.output
    assert terminal.get_viewport()[0].startswith("O")

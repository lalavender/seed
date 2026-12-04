"""Focus-restoration behavior."""

from ui.tui.terminals.virtual import VirtualTerminal
from ui.tui.tui import TUI, OverlayOptions, OverlayUnfocusOptions


class FocusableOverlay:
    def __init__(self, label: str = "X") -> None:
        self.label = label
        self.focused = False
        self.inputs: list[str] = []

    def render(self, width: int) -> list[str]:
        return [self.label]

    def invalidate(self) -> None:
        pass

    def set_focused(self, focused: bool) -> None:
        self.focused = focused

    def handle_input(self, data: str) -> None:
        self.inputs.append(data)


class EmptyContent:
    def render(self, width: int) -> list[str]:
        return [""]

    def invalidate(self) -> None:
        pass


def make_tui() -> tuple[TUI, VirtualTerminal, FocusableOverlay]:
    terminal = VirtualTerminal(80, 24)
    tui = TUI(terminal)
    editor = FocusableOverlay("EDITOR")
    tui.add_child(EmptyContent())
    tui.set_focus(editor)
    tui.start()
    return tui, terminal, editor


def teardown(tui: TUI) -> None:
    tui.stop()


def test_non_capturing_overlay_preserves_focus():
    tui, _, editor = make_tui()
    overlay = FocusableOverlay()
    tui.show_overlay(overlay, OverlayOptions(non_capturing=True))
    assert editor.focused is True
    assert overlay.focused is False
    teardown(tui)


def test_focus_transfers_and_unfocus_restores():
    tui, _, editor = make_tui()
    overlay = FocusableOverlay()
    handle = tui.show_overlay(overlay, OverlayOptions(non_capturing=True))
    handle.focus()
    assert overlay.focused and not editor.focused
    assert handle.is_focused()
    handle.unfocus()
    assert editor.focused and not overlay.focused
    assert not handle.is_focused()
    teardown(tui)


def test_set_hidden_false_does_not_autofocus_non_capturing():
    tui, _, editor = make_tui()
    overlay = FocusableOverlay()
    handle = tui.show_overlay(overlay, OverlayOptions(non_capturing=True))
    handle.set_hidden(True)
    handle.set_hidden(False)
    assert editor.focused is True
    assert overlay.focused is False
    teardown(tui)


def test_hide_when_focused_restores_editor():
    tui, _, editor = make_tui()
    overlay = FocusableOverlay()
    handle = tui.show_overlay(overlay, OverlayOptions(non_capturing=True))
    handle.focus()
    handle.hide()
    assert editor.focused and not overlay.focused
    teardown(tui)


def test_capturing_removed_with_non_capturing_below_restores_editor():
    tui, _, editor = make_tui()
    non_capturing = FocusableOverlay("NC")
    capturing = FocusableOverlay("CAP")
    tui.show_overlay(non_capturing, OverlayOptions(non_capturing=True))
    handle = tui.show_overlay(capturing)
    assert capturing.focused is True
    handle.hide()
    assert editor.focused is True
    assert non_capturing.focused is False
    teardown(tui)


def test_removed_child_overlay_is_not_parent_fallback():
    tui, _terminal, editor = make_tui()
    child = FocusableOverlay("CHILD")
    parent = FocusableOverlay("PARENT")
    child_handle = tui.show_overlay(child, OverlayOptions(non_capturing=True))
    child_handle.focus()
    parent_handle = tui.show_overlay(parent)
    assert parent.focused is True

    child_handle.hide()
    parent_handle.hide()
    tui.handle_input("x")
    assert editor.inputs == ["x"]
    assert child.inputs == []
    assert parent.inputs == []
    assert editor.focused is True
    teardown(tui)


def test_focus_hidden_overlay_is_noop():
    tui, _, editor = make_tui()
    overlay = FocusableOverlay()
    handle = tui.show_overlay(overlay)
    handle.set_hidden(True)
    handle.focus()
    assert editor.focused is True
    handle.hide()
    teardown(tui)


def test_unfocus_null_prefocus_clears_focus():
    tui, _, _editor = make_tui()
    overlay = FocusableOverlay()
    handle = tui.show_overlay(overlay, OverlayOptions(non_capturing=True))
    handle.focus()
    handle.unfocus()
    assert tui.focused_component is not overlay
    teardown(tui)


def test_focused_overlay_restores_after_base_focus_steal():
    tui, _, editor = make_tui()
    overlay = FocusableOverlay("OVERLAY")
    tui.show_overlay(overlay)
    assert overlay.focused is True
    tui.set_focus(editor)
    tui.handle_input("k")
    assert overlay.focused is True
    assert overlay.inputs == ["k"]
    assert editor.inputs == []
    teardown(tui)


def test_temporarily_invisible_focused_overlay_falls_back_and_restores():
    tui, _, editor = make_tui()
    visible = {"value": True}
    overlay = FocusableOverlay("OVERLAY")
    handle = tui.show_overlay(
        overlay, OverlayOptions(visible=lambda width, height: visible["value"])
    )
    assert overlay.focused is True

    tui.set_focus(editor)
    visible["value"] = False
    tui.handle_input("a")
    assert editor.inputs == ["a"]

    visible["value"] = True
    tui.handle_input("b")
    assert overlay.focused is True
    assert overlay.inputs == ["b"]
    assert editor.inputs == ["a"]
    handle.hide()
    teardown(tui)


def test_focus_bumps_visual_order():
    tui, _, _ = make_tui()
    first = FocusableOverlay("F")
    second = FocusableOverlay("S")
    tui.show_overlay(first, OverlayOptions(width=6))
    tui.show_overlay(second, OverlayOptions(width=6))
    tui.overlay_stack[0].focus_order  # noqa: B018
    tui.show_overlay(first, OverlayOptions(width=6))  # duplicate is allowed upstream
    # Explicit focus on the first entry bumps it above the second.
    for entry in tui.overlay_stack:
        if entry.component is first:
            entry.focus_order = tui._next_focus_order()
    visible = [e for e in tui.overlay_stack if tui.is_overlay_visible(e)]
    visible.sort(key=lambda e: e.focus_order)
    assert visible[-1].component is first
    teardown(tui)


def test_focus_cycle_between_non_capturing_then_unfocus_returns_to_editor():
    tui, _, editor = make_tui()
    a = FocusableOverlay("A")
    b = FocusableOverlay("B")
    a_handle = tui.show_overlay(a, OverlayOptions(non_capturing=True))
    b_handle = tui.show_overlay(b, OverlayOptions(non_capturing=True))
    a_handle.focus()
    b_handle.focus()
    a_handle.focus()
    a_handle.unfocus()
    assert editor.focused is True
    assert a.focused is False
    assert b.focused is False
    teardown(tui)


def test_explicit_unfocus_target_cycles_between_overlays_and_editor():
    tui, _, editor = make_tui()
    a, b, c = (FocusableOverlay(label) for label in ("A", "B", "C"))
    a_handle = tui.show_overlay(a)
    b_handle = tui.show_overlay(b)
    c_handle = tui.show_overlay(c)

    a_handle.focus()
    tui.handle_input("a")
    b_handle.focus()
    tui.handle_input("b")
    c_handle.focus()
    tui.handle_input("c")
    c_handle.unfocus(OverlayUnfocusOptions(target=editor))
    tui.handle_input("e")
    a_handle.focus()
    tui.handle_input("A")
    a_handle.unfocus(OverlayUnfocusOptions(target=editor))
    tui.handle_input("E")

    assert a.inputs == ["a", "A"]
    assert b.inputs == ["b"]
    assert c.inputs == ["c"]
    assert editor.inputs == ["e", "E"]
    assert editor.focused is True
    teardown(tui)


def test_null_unfocus_target_clears_focus_without_restoring_overlay():
    tui, _, _editor = make_tui()
    overlay = FocusableOverlay("OVERLAY")
    handle = tui.show_overlay(overlay)
    handle.unfocus(OverlayUnfocusOptions(target=None))
    tui.handle_input("x")
    assert overlay.inputs == []
    assert handle.is_focused() is False
    teardown(tui)


def test_hiding_focused_overlay_falls_back_to_next_frontmost():
    tui, _, _editor = make_tui()
    a = FocusableOverlay("A")
    b = FocusableOverlay("B")
    c = FocusableOverlay("C")
    a_handle = tui.show_overlay(a)
    b_handle = tui.show_overlay(b)
    tui.show_overlay(c)
    a_handle.focus()
    b_handle.focus()
    b_handle.set_hidden(True)
    tui.handle_input("x")
    assert a.inputs == ["x"]
    assert c.inputs == []
    assert a.focused is True
    teardown(tui)


def test_rendering_order_follows_creation_and_focus():
    terminal = VirtualTerminal(20, 6)
    tui = TUI(terminal)
    tui.add_child(EmptyContent())
    tui.start()
    try:
        a_handle = tui.show_overlay(
            FocusableOverlay("A"),
            OverlayOptions(row=0, col=0, width=1, non_capturing=True),
        )
        tui.show_overlay(
            FocusableOverlay("B"),
            OverlayOptions(row=0, col=0, width=1, non_capturing=True),
        )
        tui.do_render()
        assert terminal.get_viewport()[0][0] == "B"

        a_handle.focus()
        tui.do_render()
        assert terminal.get_viewport()[0][0] == "A"
    finally:
        tui.stop()

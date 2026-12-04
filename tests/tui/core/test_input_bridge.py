"""TUI terminal-report handling and input routing."""

import asyncio

from ui.tui.container import Container
from ui.tui.images import CellDimensions, get_cell_dimensions
from ui.tui.terminals.virtual import VirtualTerminal
from ui.tui.tui import TUI


class DemoComponent:
    def __init__(self) -> None:
        self.received: list[str] = []
        self.focused = False

    def render(self, width: int) -> list[str]:
        return ["x" * min(width, 3)]

    def invalidate(self) -> None:
        pass

    def set_focused(self, focused: bool) -> None:
        self.focused = focused

    def handle_input(self, data: str) -> None:
        self.received.append(data)


class ClickableComponent:
    def __init__(self, lines: list[str] | None = None) -> None:
        self.lines = lines or ["click target"]
        self.clicks: list[tuple[int, int, int]] = []
        self.received: list[str] = []
        self.focused = False

    def render(self, width: int) -> list[str]:
        return self.lines

    def invalidate(self) -> None:
        pass

    def set_focused(self, focused: bool) -> None:
        self.focused = focused

    def handle_input(self, data: str) -> None:
        self.received.append(data)

    def handle_click(self, x: int, y: int, width: int) -> bool:
        self.clicks.append((x, y, width))
        return True


def make_tui() -> tuple[TUI, VirtualTerminal]:
    terminal = VirtualTerminal(20, 5)
    tui = TUI(terminal)
    return tui, terminal


def test_input_listeners_can_consume_and_rewrite():
    tui, _ = make_tui()
    component = DemoComponent()
    tui.add_child(component)
    tui.set_focus(component)

    def consume(data: str) -> dict[str, bool] | None:
        if data == "a":
            return {"consume": True}
        if data == "b":
            return {"data": "B"}
        return None

    tui.add_input_listener(consume)
    tui.handle_input("a")
    tui.handle_input("b")
    assert component.received == ["B"]


def test_input_listener_removal():
    tui, _ = make_tui()
    component = DemoComponent()
    tui.add_child(component)
    tui.set_focus(component)
    calls: list[str] = []
    remove = tui.add_input_listener(lambda data: calls.append(data) or None)
    tui.handle_input("x")
    remove()
    tui.handle_input("y")
    assert calls == ["x"]
    assert component.received == ["x", "y"]


def test_mouse_reports_are_consumed_before_focused_component():
    tui, _ = make_tui()
    component = ClickableComponent()
    tui.add_child(component)
    tui.set_focus(component)
    tui.do_render()
    tui.handle_input("\x1b[<35;1;1M")  # motion report
    tui.handle_input("\x1b[<0;1;1m")  # left release
    assert component.received == []


def test_sgr_mouse_left_click_dispatches_to_nested_component():
    tui, _ = make_tui()
    component = ClickableComponent(["first", "second"])
    container = Container()
    container.add_child(component)
    tui.add_child(container)
    tui.do_render()
    tui.handle_input("\x1b[<0;3;2M")
    tui.handle_input("\x1b[<0;3;2M")
    assert component.clicks == [(2, 1, 20)]


def test_sgr_mouse_single_click_does_not_dispatch():
    tui, _ = make_tui()
    component = ClickableComponent()
    tui.add_child(component)
    tui.do_render()
    tui.handle_input("\x1b[<0;1;1M")
    assert component.clicks == []


def test_sgr_mouse_non_left_button_is_consumed_without_dispatch():
    tui, _ = make_tui()
    component = ClickableComponent()
    tui.add_child(component)
    tui.set_focus(component)
    tui.do_render()
    tui.handle_input("\x1b[<2;1;1M")
    assert component.clicks == []


def test_debug_key_calls_callback():
    tui, _ = make_tui()
    called: list[bool] = []
    tui.set_on_debug(lambda: called.append(True))
    tui.handle_input("\x1b[100;6u")  # shift+ctrl+d in Kitty CSI-u
    assert called


def test_cell_size_response_updates_dimensions():
    tui, _ = make_tui()
    from ui.tui.images import set_cell_dimensions

    set_cell_dimensions(CellDimensions(width_px=9, height_px=18))
    tui.handle_input("\x1b[6;20;10t")
    dims = get_cell_dimensions()
    assert dims.width_px == 10
    assert dims.height_px == 20
    set_cell_dimensions(CellDimensions())


def test_key_release_filtered_unless_requested():
    tui, _ = make_tui()
    component = DemoComponent()
    tui.add_child(component)
    tui.set_focus(component)
    tui.handle_input("\x1b[97;1:3u")  # kitty 'a' release
    assert component.received == []
    component.wants_key_release = True  # type: ignore[attr-defined]
    tui.handle_input("\x1b[97;1:3u")
    assert component.received


def test_color_scheme_notification_forwarded():
    tui, terminal = make_tui()
    schemes: list[str] = []
    tui.on_terminal_color_scheme_change(lambda scheme: schemes.append(scheme))
    tui.handle_input("\x1b[?997;1n")
    assert schemes == ["dark"]
    assert terminal.output == ""


def test_background_color_query_resolves():
    async def scenario() -> None:
        tui, _terminal = make_tui()
        task = asyncio.create_task(tui.query_terminal_background_color(500))
        await asyncio.sleep(0)
        tui.handle_input("\x1b]11;rgb:0a0b/1a1b/2a2b\x07")
        rgb = await task
        assert rgb is not None
        assert (rgb.r, rgb.g, rgb.b) == (0x0A, 0x1A, 0x2A)

    asyncio.run(scenario())


def test_background_color_query_timeout():
    async def scenario() -> None:
        tui, _ = make_tui()
        rgb = await tui.query_terminal_background_color(10)
        assert rgb is None

    asyncio.run(scenario())


def test_color_scheme_query_resolves_and_times_out():
    async def scenario() -> None:
        tui, _ = make_tui()
        task = asyncio.create_task(tui.query_terminal_color_scheme(500))
        await asyncio.sleep(0)
        tui.handle_input("\x1b[?997;2n")
        assert await task == "light"

        tui2, _ = make_tui()
        assert await tui2.query_terminal_color_scheme(10) is None

    asyncio.run(scenario())

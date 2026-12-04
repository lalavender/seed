"""TUI integration with real components."""

import asyncio

from ui.tui.components.box import Box
from ui.tui.components.input import Input
from ui.tui.components.select_list import SelectItem, SelectList
from ui.tui.components.text import Text
from ui.tui.terminals.virtual import VirtualTerminal
from ui.tui.tui import TUI


def viewport_text(terminal: VirtualTerminal) -> list[str]:
    return [line.rstrip() for line in terminal.get_viewport()]


def test_text_and_box_render_to_screen():
    async def scenario() -> None:
        terminal = VirtualTerminal(20, 6)
        tui = TUI(terminal)
        box = Box(padding_x=1, padding_y=0)
        box.add_child(Text("hello", padding_x=0, padding_y=0))
        tui.add_child(box)
        tui.start()
        await asyncio.sleep(0.05)
        assert viewport_text(terminal)[0] == " hello"
        tui.stop()

    asyncio.run(scenario())


def test_focused_input_receives_keys_and_submits():
    async def scenario() -> None:
        terminal = VirtualTerminal(20, 3)
        tui = TUI(terminal)
        field = Input()
        submitted: list[str] = []
        field.set_on_submit(submitted.append)
        tui.add_child(field)
        tui.set_focus(field)
        tui.start()
        await asyncio.sleep(0.03)

        terminal.send_input("hi")
        await asyncio.sleep(0.03)
        assert viewport_text(terminal)[0].startswith("> hi")

        terminal.send_input("\r")
        await asyncio.sleep(0.03)
        assert submitted == ["hi"]
        tui.stop()

    asyncio.run(scenario())


def test_select_list_keyboard_navigation_in_tui():
    async def scenario() -> None:
        terminal = VirtualTerminal(30, 6)
        tui = TUI(terminal)
        items = [SelectItem("one", "one"), SelectItem("two", "two")]
        selected: list[SelectItem] = []
        select = SelectList(
            items,
            5,
            type(
                "Theme",
                (),
                {
                    "selected_text": staticmethod(lambda text: text),
                    "description": staticmethod(lambda text: text),
                    "scroll_info": staticmethod(lambda text: text),
                    "no_match": staticmethod(lambda text: text),
                },
            )(),  # type: ignore[arg-type]
        )
        select.set_on_select(selected.append)
        tui.add_child(select)
        tui.set_focus(select)
        tui.start()
        await asyncio.sleep(0.03)

        terminal.send_input("\x1b[B")
        await asyncio.sleep(0.02)
        terminal.send_input("\r")
        await asyncio.sleep(0.02)
        assert selected == [items[1]]
        assert "→ two" in viewport_text(terminal)[1]
        tui.stop()

    asyncio.run(scenario())


def test_resize_reflows_text():
    async def scenario() -> None:
        terminal = VirtualTerminal(10, 4)
        tui = TUI(terminal)
        tui.add_child(Text("hello world", padding_x=0, padding_y=0))
        tui.start()
        await asyncio.sleep(0.05)
        assert viewport_text(terminal)[0] == "hello"

        terminal.resize(20, 4)
        await asyncio.sleep(0.06)
        assert viewport_text(terminal)[0] == "hello world"
        tui.stop()

    asyncio.run(scenario())


def test_overlay_input_focus_switch():
    async def scenario() -> None:
        terminal = VirtualTerminal(20, 5)
        tui = TUI(terminal)
        field = Input()
        tui.add_child(field)
        tui.set_focus(field)
        tui.start()
        await asyncio.sleep(0.03)

        overlay_input = Input()
        tui.show_overlay(overlay_input)
        await asyncio.sleep(0.03)
        terminal.send_input("overlay")
        await asyncio.sleep(0.03)
        assert overlay_input.get_value() == "overlay"
        assert field.get_value() == ""

        tui.hide_overlay()
        await asyncio.sleep(0.03)
        terminal.send_input("base")
        await asyncio.sleep(0.03)
        assert field.get_value() == "base"
        tui.stop()

    asyncio.run(scenario())

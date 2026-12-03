"""Differential renderer tests."""

import asyncio

from ui.tui.component import CURSOR_MARKER
from ui.tui.terminals.virtual import VirtualTerminal
from ui.tui.tui import TUI


class DemoComponent:
    def __init__(self, lines: list[str] | None = None) -> None:
        self.lines = lines or []

    def render(self, width: int) -> list[str]:
        return self.lines

    def invalidate(self) -> None:
        pass


class LoggingTerminal(VirtualTerminal):
    def __init__(self, columns: int = 40, rows: int = 10) -> None:
        super().__init__(columns, rows)
        self.writes: list[str] = []

    def write(self, data: str) -> None:
        self.writes.append(data)
        super().write(data)

    def getWrites(self) -> str:
        return "".join(self.writes)

    def clearWrites(self) -> None:
        self.writes = []


async def settle(seconds: float = 0.05) -> None:
    await asyncio.sleep(seconds)


def test_first_render_outputs_all_lines():
    async def scenario() -> None:
        terminal = VirtualTerminal(20, 5)
        tui = TUI(terminal)
        tui.add_child(DemoComponent(["hello"]))
        tui.start()
        await settle()
        assert terminal.output.startswith("\x1b[?2004h")
        assert "hello" in terminal.output
        assert "\x1b[?2026h" in terminal.output
        assert "\x1b[?2026l" in terminal.output
        tui.stop()

    asyncio.run(scenario())


def test_single_line_change_rewrites_only_that_line():
    async def scenario() -> None:
        terminal = LoggingTerminal(20, 5)
        tui = TUI(terminal)
        component = DemoComponent(["a  ", "b  ", "c  "])
        tui.add_child(component)
        tui.start()
        await settle()
        terminal.clearWrites()

        component.lines = ["a  ", "X  ", "c  "]
        tui.request_render()
        await settle()
        writes = terminal.getWrites()
        assert "X  " in writes
        assert "b  " not in writes
        tui.stop()

    asyncio.run(scenario())


def test_width_change_forces_full_redraw():
    async def scenario() -> None:
        terminal = LoggingTerminal(20, 5)
        tui = TUI(terminal)
        tui.add_child(DemoComponent(["a  ", "b  "]))
        tui.start()
        await settle()
        terminal.clearWrites()

        terminal.resize(10, 5)
        tui.request_render()
        await settle()
        writes = terminal.getWrites()
        assert "\x1b[2J\x1b[H\x1b[3J" in writes
        assert tui.full_redraw_count >= 2
        tui.stop()

    asyncio.run(scenario())


def test_cursor_marker_stripped_and_cursor_positioned():
    async def scenario() -> None:
        terminal = LoggingTerminal(20, 5)
        tui = TUI(terminal, show_hardware_cursor=True)
        component = DemoComponent([f"ab{CURSOR_MARKER}cd"])
        tui.add_child(component)
        tui.start()
        await settle()
        assert CURSOR_MARKER not in terminal.output
        assert "\x1b[3G" in terminal.output
        assert "\x1b[?25h" in terminal.output
        tui.stop()

    asyncio.run(scenario())


def test_line_resets_appended():
    async def scenario() -> None:
        terminal = VirtualTerminal(20, 5)
        tui = TUI(terminal)
        tui.add_child(DemoComponent(["plain"]))
        tui.start()
        await settle()
        assert "plain" + "\x1b[0m\x1b]8;;\x07" in terminal.output
        tui.stop()

    asyncio.run(scenario())


def test_content_shrink_clears_rows_when_enabled():
    async def scenario() -> None:
        terminal = LoggingTerminal(20, 5)
        tui = TUI(terminal)
        component = DemoComponent(["one", "two", "three"])
        tui.add_child(component)
        tui.set_clear_on_shrink(True)
        tui.start()
        await settle()
        terminal.clearWrites()
        component.lines = ["one"]
        tui.request_render()
        await settle()
        assert "\x1b[2J\x1b[H\x1b[3J" in terminal.getWrites()
        tui.stop()

    asyncio.run(scenario())


def test_rendered_width_overflow_raises():
    terminal = VirtualTerminal(5, 5)
    tui = TUI(terminal)
    component = DemoComponent(["ok"])
    tui.add_child(component)
    tui.do_render()
    component.lines = ["toolong"]
    try:
        tui.do_render()
    except RuntimeError as exc:
        assert "exceeds terminal width" in str(exc)
    else:
        raise AssertionError("expected width overflow to raise")


def test_force_render_resets_buffers():
    async def scenario() -> None:
        terminal = LoggingTerminal(20, 5)
        tui = TUI(terminal)
        tui.add_child(DemoComponent(["x"]))
        tui.start()
        await settle()
        tui.request_render(force=True)
        await settle()
        assert "\x1b[2J\x1b[H\x1b[3J" in terminal.getWrites()
        tui.stop()

    asyncio.run(scenario())

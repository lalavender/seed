"""工具块鼠标点击展开/折叠测试。"""

from coding_agent.modes.interactive.components.tool_ui.tool_execution import (
    ToolExecutionComponent,
)
from coding_agent.modes.interactive.theme.theme import init_theme
from ui.tui import TUI
from ui.tui.terminals.virtual import VirtualTerminal


def test_tool_block_click_toggles_expanded_state() -> None:
    init_theme("dark")
    component = ToolExecutionComponent(
        "bash", "call-1", {"command": "echo hi"}, None, None, None, "/tmp"
    )
    assert component.expanded is False
    row = next(index for index, line in enumerate(component.render(80)) if line.strip())
    assert component.handle_click(0, row, 80)
    assert component.expanded is True
    assert component.handle_click(0, row, 80)
    assert component.expanded is False


def test_tui_dispatches_click_to_tool_block() -> None:
    init_theme("dark")
    terminal = VirtualTerminal(80, 24)
    tui = TUI(terminal)
    component = ToolExecutionComponent(
        "bash", "call-1", {"command": "echo hi"}, None, None, None, "/tmp"
    )
    tui.add_child(component)
    tui.do_render()
    row = next(index for index, line in enumerate(tui.previous_lines) if line.strip())
    tui.handle_input(f"\x1b[<0;1;{row + 1}M")
    tui.handle_input(f"\x1b[<0;1;{row + 1}M")
    assert component.expanded is True

    tui.do_render()
    row = next(index for index, line in enumerate(tui.previous_lines) if line.strip())
    tui.handle_input(f"\x1b[<0;1;{row + 1}M")
    tui.handle_input(f"\x1b[<0;1;{row + 1}M")
    assert component.expanded is False

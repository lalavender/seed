"""Thinking 块的鼠标折叠测试。"""

from typing import Any

from coding_agent.modes.interactive.components.messages.assistant_message import (
    AssistantMessageComponent,
)
from coding_agent.modes.interactive.theme.theme import init_theme
from coding_agent.utils.text import strip_ansi


def _message() -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": [{"type": "thinking", "thinking": "secret plan"}],
        "api": "faux",
        "provider": "faux",
        "model": "faux-1",
        "usage": {},
        "stopReason": "stop",
        "timestamp": 1,
    }


def _plain_lines(component: AssistantMessageComponent) -> list[str]:
    return [strip_ansi(line) for line in component.render(80)]


def test_click_collapses_and_expands_visible_thinking() -> None:
    init_theme("dark")
    component = AssistantMessageComponent(_message(), hideThinkingBlock=False)
    lines = _plain_lines(component)
    row = next(i for i, line in enumerate(lines) if "secret plan" in line)

    assert component.handle_click(0, row, 80)
    lines = _plain_lines(component)
    assert not any("secret plan" in line for line in lines)
    assert any("Thinking..." in line for line in lines)

    row = next(i for i, line in enumerate(lines) if "Thinking..." in line)
    assert component.handle_click(0, row, 80)
    assert any("secret plan" in line for line in _plain_lines(component))


def test_click_expands_thinking_hidden_by_setting() -> None:
    init_theme("dark")
    component = AssistantMessageComponent(_message(), hideThinkingBlock=True)
    lines = _plain_lines(component)
    row = next(i for i, line in enumerate(lines) if "Thinking..." in line)

    assert component.handle_click(0, row, 80)
    assert any("secret plan" in line for line in _plain_lines(component))


def test_tui_click_on_thinking_block_toggles_it() -> None:
    from ui.tui import TUI
    from ui.tui.terminals.virtual import VirtualTerminal

    init_theme("dark")
    terminal = VirtualTerminal(80, 24)
    tui = TUI(terminal)
    component = AssistantMessageComponent(_message(), hideThinkingBlock=False)
    tui.add_child(component)
    tui.do_render()

    lines = [strip_ansi(line) for line in tui.previous_lines]
    row = next(i for i, line in enumerate(lines) if "secret plan" in line)
    tui.handle_input(f"\x1b[<0;1;{row + 1}M")
    tui.handle_input(f"\x1b[<0;1;{row + 1}M")
    tui.do_render()

    lines = [strip_ansi(line) for line in tui.previous_lines]
    assert not any("secret plan" in line for line in lines)


def test_fold_state_survives_component_rebuild() -> None:
    init_theme("dark")
    message = _message()
    state: dict[int, bool] = {}
    first = AssistantMessageComponent(
        message, hideThinkingBlock=False, thinking_expanded=state
    )
    row = next(
        index for index, line in enumerate(_plain_lines(first)) if "secret plan" in line
    )
    assert first.handle_click(0, row, 80)
    assert state == {0: False}

    rebuilt = AssistantMessageComponent(
        message, hideThinkingBlock=False, thinking_expanded=state
    )
    assert not any("secret plan" in line for line in _plain_lines(rebuilt))


def test_tui_double_click_expands_thinking_hidden_by_setting() -> None:
    from ui.tui import TUI
    from ui.tui.terminals.virtual import VirtualTerminal

    init_theme("dark")
    terminal = VirtualTerminal(80, 24)
    tui = TUI(terminal)
    component = AssistantMessageComponent(_message(), hideThinkingBlock=True)
    tui.add_child(component)
    tui.do_render()

    lines = [strip_ansi(line) for line in tui.previous_lines]
    row = next(i for i, line in enumerate(lines) if "Thinking..." in line)
    tui.handle_input(f"\x1b[<0;1;{row + 1}M")
    tui.handle_input(f"\x1b[<0;1;{row + 1}M")
    tui.do_render()

    assert any("secret plan" in line for line in _plain_lines(component))

"""交互式工具调用渲染测试。"""

from coding_agent.modes.interactive.components.tool_ui.tool_execution import (
    ToolExecutionComponent,
    get_tool_call_display_args,
)
from coding_agent.theme import init_theme
from coding_agent.utils.text import strip_ansi


def _render(component: ToolExecutionComponent) -> str:
    return "\n".join(strip_ansi(line) for line in component.render(80))


def test_get_tool_call_display_args_keeps_valid_arguments() -> None:
    assert get_tool_call_display_args({"arguments": {"command": "ls"}}) == {
        "command": "ls"
    }


def test_get_tool_call_display_args_recovers_partial_json() -> None:
    tool_call = {
        "name": "bash",
        "arguments": {},
        "argumentsError": (
            "Unterminated string starting at: line 1 column 13 (char 12)\n\n"
            'Received arguments:\n{"command": "rg -n \\"def fg\\" file'
        ),
    }

    assert get_tool_call_display_args(tool_call) == {"command": 'rg -n "def fg" file'}


def test_bash_tool_component_shows_command() -> None:
    init_theme("dark")
    component = ToolExecutionComponent(
        "bash", "call-1", {"command": "echo hi"}, None, None, "/tmp"
    )

    assert "$ echo hi" in _render(component)


def test_bash_tool_component_updates_command() -> None:
    init_theme("dark")
    component = ToolExecutionComponent("bash", "call-2", {}, None, None, "/tmp")

    component.update_args({"command": "pwd"})

    assert "$ pwd" in _render(component)


def test_bash_tool_component_recovers_command_from_error() -> None:
    init_theme("dark")
    tool_call = {
        "name": "bash",
        "arguments": {},
        "argumentsError": (
            "Unterminated string starting at: line 1 column 13 (char 12)\n\n"
            'Received arguments:\n{"command": "rg -n \\"def fg\\" file'
        ),
    }
    component = ToolExecutionComponent(
        "bash",
        "call-3",
        get_tool_call_display_args(tool_call),
        None,
        None,
        "/tmp",
    )

    assert '$ rg -n "def fg" file' in _render(component)


def test_tool_component_honours_show_images_setting() -> None:
    init_theme("dark")
    component = ToolExecutionComponent(
        "bash", "call-4", {}, None, None, "/tmp", show_images=False
    )

    assert component.show_images is False

"""Public API surface checks."""

import inspect

import ui.tui


def test_cursor_marker_value():
    assert ui.tui.CURSOR_MARKER == "\x1b_pi:c\x07"


def test_component_and_container_contract():
    container = ui.tui.Container()
    text = ui.tui.Text("hi")
    container.add_child(text)
    container.invalidate()
    container.remove_child(text)
    assert container.children == []


def test_tui_public_methods():
    for name in (
        "start",
        "stop",
        "request_render",
        "handle_input",
        "set_focus",
        "show_overlay",
        "hide_overlay",
        "has_overlay",
        "add_input_listener",
        "remove_input_listener",
        "set_clear_on_shrink",
        "set_show_hardware_cursor",
        "query_terminal_background_color",
        "query_terminal_color_scheme",
        "add_child",
        "render",
    ):
        assert callable(getattr(ui.tui.TUI, name))


def test_terminal_protocol_members():
    for name in (
        "start",
        "stop",
        "drain_input",
        "write",
        "columns",
        "rows",
        "kitty_protocol_active",
        "hide_cursor",
        "show_cursor",
        "set_title",
        "set_progress",
    ):
        assert hasattr(ui.tui.Terminal, name)


def test_keybindings_exposes_all_actions():
    kb = ui.tui.get_keybindings()
    for action in (
        "tui.select.up",
        "tui.select.down",
        "tui.select.confirm",
        "tui.select.cancel",
        "tui.input.submit",
        "tui.editor.undo",
        "tui.editor.yank",
        "tui.editor.deleteCharBackward",
        "tui.editor.cursorWordLeft",
    ):
        assert kb.get_keys(action)


def test_editor_is_component():
    from ui.tui.components.editor import Editor

    assert inspect.isclass(Editor)
    for name in ("render", "handle_input", "invalidate", "get_text", "set_text"):
        assert hasattr(Editor, name)

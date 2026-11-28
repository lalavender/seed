"""Public API surface checks."""

import inspect

import ui.tui

UPSTREAM_EXPORTS = {
    # Autocomplete
    "AutocompleteItem",
    "AutocompleteProvider",
    "AutocompleteSuggestions",
    "CombinedAutocompleteProvider",
    "SlashCommand",
    # Components
    "Box",
    "CancellableLoader",
    "Editor",
    "EditorOptions",
    "EditorTheme",
    "Image",
    "ImageOptions",
    "ImageTheme",
    "Input",
    "Loader",
    "LoaderIndicatorOptions",
    "DefaultTextStyle",
    "Markdown",
    "MarkdownOptions",
    "MarkdownTheme",
    "SelectItem",
    "SelectList",
    "SelectListLayoutOptions",
    "SelectListTheme",
    "SelectListTruncatePrimaryContext",
    "SettingItem",
    "SettingsList",
    "SettingsListTheme",
    "Spacer",
    "Text",
    "TruncatedText",
    "EditorComponent",
    # Fuzzy
    "FuzzyMatch",
    "fuzzy_filter",
    "fuzzy_match",
    # Keybindings
    "get_keybindings",
    "Keybinding",
    "KeybindingConflict",
    "KeybindingDefinition",
    "KeybindingDefinitions",
    "KeybindingsConfig",
    "KeybindingsManager",
    "set_keybindings",
    "TUI_KEYBINDINGS",
    # Keys
    "decode_kitty_printable",
    "is_key_release",
    "is_key_repeat",
    "is_kitty_protocol_active",
    "Key",
    "KeyEventType",
    "KeyId",
    "matches_key",
    "parse_key",
    "set_kitty_protocol_active",
    # Input buffering
    "StdinBuffer",
    "StdinBufferOptions",
    # Terminal
    "ProcessTerminal",
    "Terminal",
    # Colors
    "parse_osc11_background_color",
    "parse_terminal_color_scheme_report",
    "RgbColor",
    "TerminalColorScheme",
    # Images
    "allocate_image_id",
    "CellDimensions",
    "calculate_image_rows",
    "delete_all_kitty_images",
    "delete_kitty_image",
    "detect_capabilities",
    "encode_iterm2",
    "encode_kitty",
    "get_capabilities",
    "get_cell_dimensions",
    "get_gif_dimensions",
    "get_image_dimensions",
    "get_jpeg_dimensions",
    "get_png_dimensions",
    "get_webp_dimensions",
    "hyperlink",
    "ImageDimensions",
    "ImageProtocol",
    "ImageRenderOptions",
    "image_fallback",
    "render_image",
    "reset_capabilities_cache",
    "set_capabilities",
    "set_cell_dimensions",
    "TerminalCapabilities",
    # Core
    "Component",
    "Container",
    "CURSOR_MARKER",
    "Focusable",
    "is_focusable",
    "OverlayAnchor",
    "OverlayHandle",
    "OverlayMargin",
    "OverlayOptions",
    "OverlayUnfocusOptions",
    "SizeValue",
    "TUI",
    # Utils
    "slice_by_column",
    "truncate_to_width",
    "visible_width",
    "wrap_text_with_ansi",
}


def test_all_upstream_exports_exist():
    missing = sorted(name for name in UPSTREAM_EXPORTS if not hasattr(ui.tui, name))
    assert missing == []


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
        "move_by",
        "hide_cursor",
        "show_cursor",
        "clear_line",
        "clear_from_cursor",
        "clear_screen",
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
        assert kb.get_definition(action) is not None


def test_editor_is_component():
    from ui.tui.components.editor import Editor

    assert inspect.isclass(Editor)
    for name in ("render", "handle_input", "invalidate", "get_text", "set_text"):
        assert hasattr(Editor, name)

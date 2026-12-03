"""Public API: classes use PascalCase; functions, methods, and variables use snake_case."""

# Autocomplete support
from .autocomplete import (
    AutocompleteItem,
    AutocompleteProvider,
    AutocompleteSuggestions,
    CombinedAutocompleteProvider,
    SlashCommand,
)

# Components
from .component import CURSOR_MARKER, Component, Focusable, is_focusable
from .components.box import Box
from .components.cancellable_loader import CancellableLoader
from .components.editor import Editor, EditorOptions, EditorTheme
from .components.image import Image, ImageOptions, ImageTheme
from .components.input import Input
from .components.loader import Loader, LoaderIndicatorOptions
from .components.markdown import (
    DefaultTextStyle,
    Markdown,
    MarkdownOptions,
    MarkdownTheme,
)
from .components.select_list import (
    SelectItem,
    SelectList,
    SelectListLayoutOptions,
    SelectListTheme,
)
from .components.settings_list import (
    SettingItem,
    SettingsList,
    SettingsListOptions,
    SettingsListTheme,
)
from .components.spacer import Spacer
from .components.text import Text
from .components.truncated_text import TruncatedText
from .container import Container
from .editor_component import EditorComponent

# Fuzzy matching
from .fuzzy import fuzzy_filter, fuzzy_match

# Terminal image support
from .images import (
    CellDimensions,
    ImageDimensions,
    ImageProtocol,
    ImageRenderOptions,
    allocate_image_id,
    delete_kitty_image,
    get_capabilities,
    get_cell_dimensions,
    get_image_dimensions,
    hyperlink,
    image_fallback,
    is_image_line,
    render_image,
    set_cell_dimensions,
)
from .input.buffer import StdinBuffer, StdinBufferOptions

# Keybindings
from .input.keybindings import (
    TUI_KEYBINDINGS,
    Keybinding,
    KeybindingDefinition,
    KeybindingsConfig,
    KeybindingsManager,
    get_keybindings,
    set_keybindings,
)

# Keyboard input handling
from .input.keys import (
    Key,
    KeyId,
    decode_kitty_printable,
    decode_printable_key,
    is_key_release,
    matches_key,
    set_kitty_protocol_active,
)

# Terminal interface and implementations
from .terminal import Terminal

# Terminal colors
from .terminal_colors import (
    RgbColor,
    TerminalColorScheme,
    is_osc11_background_color_response,
    parse_osc11_background_color,
    parse_terminal_color_scheme_report,
)
from .terminals import ProcessTerminal

# Utilities
from .text.slice import slice_by_column, truncate_to_width
from .text.width import visible_width
from .text.wrap import wrap_text_with_ansi

# Core TUI types
from .tui import TUI, OverlayOptions

__all__ = [
    "CURSOR_MARKER",
    "TUI",
    "TUI_KEYBINDINGS",
    "AutocompleteItem",
    "AutocompleteProvider",
    "AutocompleteSuggestions",
    "Box",
    "CancellableLoader",
    "CellDimensions",
    "CombinedAutocompleteProvider",
    "Component",
    "Container",
    "DefaultTextStyle",
    "Editor",
    "EditorComponent",
    "EditorOptions",
    "EditorTheme",
    "Focusable",
    "Image",
    "ImageDimensions",
    "ImageOptions",
    "ImageProtocol",
    "ImageRenderOptions",
    "ImageTheme",
    "Input",
    "Key",
    "KeyId",
    "Keybinding",
    "KeybindingDefinition",
    "KeybindingsConfig",
    "KeybindingsManager",
    "Loader",
    "LoaderIndicatorOptions",
    "Markdown",
    "MarkdownOptions",
    "MarkdownTheme",
    "OverlayOptions",
    "ProcessTerminal",
    "RgbColor",
    "SelectItem",
    "SelectList",
    "SelectListLayoutOptions",
    "SelectListTheme",
    "SettingItem",
    "SettingsList",
    "SettingsListOptions",
    "SettingsListTheme",
    "SlashCommand",
    "Spacer",
    "StdinBuffer",
    "StdinBufferOptions",
    "Terminal",
    "TerminalColorScheme",
    "Text",
    "TruncatedText",
    "allocate_image_id",
    "decode_kitty_printable",
    "decode_printable_key",
    "delete_kitty_image",
    "fuzzy_filter",
    "fuzzy_match",
    "get_capabilities",
    "get_cell_dimensions",
    "get_image_dimensions",
    "get_keybindings",
    "hyperlink",
    "image_fallback",
    "is_focusable",
    "is_image_line",
    "is_key_release",
    "is_osc11_background_color_response",
    "matches_key",
    "parse_osc11_background_color",
    "parse_terminal_color_scheme_report",
    "render_image",
    "set_cell_dimensions",
    "set_keybindings",
    "set_kitty_protocol_active",
    "slice_by_column",
    "truncate_to_width",
    "visible_width",
    "wrap_text_with_ansi",
]

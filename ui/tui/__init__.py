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
    SelectListTruncatePrimaryContext,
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
from .fuzzy import FuzzyMatch, fuzzy_filter, fuzzy_match

# Terminal image support
from .images import (
    CellDimensions,
    ImageDimensions,
    ImageProtocol,
    ImageRenderOptions,
    TerminalCapabilities,
    allocate_image_id,
    calculate_image_rows,
    delete_all_kitty_images,
    delete_kitty_image,
    detect_capabilities,
    encode_iterm2,
    encode_kitty,
    get_capabilities,
    get_cell_dimensions,
    get_gif_dimensions,
    get_image_dimensions,
    get_jpeg_dimensions,
    get_png_dimensions,
    get_webp_dimensions,
    hyperlink,
    image_fallback,
    is_image_line,
    render_image,
    reset_capabilities_cache,
    set_capabilities,
    set_cell_dimensions,
)
from .input.buffer import StdinBuffer, StdinBufferEvent, StdinBufferOptions

# Keybindings
from .input.keybindings import (
    TUI_KEYBINDINGS,
    Keybinding,
    KeybindingConflict,
    KeybindingDefinition,
    KeybindingDefinitions,
    KeybindingsConfig,
    KeybindingsManager,
    get_keybindings,
    set_keybindings,
)

# Keyboard input handling
from .input.keys import (
    Key,
    KeyEventType,
    KeyId,
    decode_kitty_printable,
    decode_printable_key,
    is_key_release,
    is_key_repeat,
    is_kitty_protocol_active,
    matches_key,
    parse_key,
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
from .tui import (
    TUI,
    OverlayAnchor,
    OverlayHandle,
    OverlayMargin,
    OverlayOptions,
    OverlayUnfocusOptions,
    SizeValue,
)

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
    "FuzzyMatch",
    "Image",
    "ImageDimensions",
    "ImageOptions",
    "ImageProtocol",
    "ImageRenderOptions",
    "ImageTheme",
    "Input",
    "Key",
    "KeyEventType",
    "KeyId",
    "Keybinding",
    "KeybindingConflict",
    "KeybindingDefinition",
    "KeybindingDefinitions",
    "KeybindingsConfig",
    "KeybindingsManager",
    "Loader",
    "LoaderIndicatorOptions",
    "Markdown",
    "MarkdownOptions",
    "MarkdownTheme",
    "OverlayAnchor",
    "OverlayHandle",
    "OverlayMargin",
    "OverlayOptions",
    "OverlayUnfocusOptions",
    "ProcessTerminal",
    "RgbColor",
    "SelectItem",
    "SelectList",
    "SelectListLayoutOptions",
    "SelectListTheme",
    "SelectListTruncatePrimaryContext",
    "SettingItem",
    "SettingsList",
    "SettingsListOptions",
    "SettingsListTheme",
    "SizeValue",
    "SlashCommand",
    "Spacer",
    "StdinBuffer",
    "StdinBufferEvent",
    "StdinBufferOptions",
    "Terminal",
    "TerminalCapabilities",
    "TerminalColorScheme",
    "Text",
    "TruncatedText",
    "allocate_image_id",
    "calculate_image_rows",
    "decode_kitty_printable",
    "decode_printable_key",
    "delete_all_kitty_images",
    "delete_kitty_image",
    "detect_capabilities",
    "encode_iterm2",
    "encode_kitty",
    "fuzzy_filter",
    "fuzzy_match",
    "get_capabilities",
    "get_cell_dimensions",
    "get_gif_dimensions",
    "get_image_dimensions",
    "get_jpeg_dimensions",
    "get_keybindings",
    "get_png_dimensions",
    "get_webp_dimensions",
    "hyperlink",
    "image_fallback",
    "is_focusable",
    "is_image_line",
    "is_key_release",
    "is_key_repeat",
    "is_kitty_protocol_active",
    "is_osc11_background_color_response",
    "matches_key",
    "parse_key",
    "parse_osc11_background_color",
    "parse_terminal_color_scheme_report",
    "render_image",
    "reset_capabilities_cache",
    "set_capabilities",
    "set_cell_dimensions",
    "set_keybindings",
    "set_kitty_protocol_active",
    "slice_by_column",
    "truncate_to_width",
    "visible_width",
    "wrap_text_with_ansi",
]

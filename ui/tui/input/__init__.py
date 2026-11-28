"""Input handling: stdin buffering, key matching, keybindings, native modifiers."""

from .buffer import StdinBuffer, StdinBufferEvent, StdinBufferOptions
from .keybindings import (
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
from .keys import (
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
from .native_modifiers import ModifierKey, is_native_modifier_pressed

__all__ = [
    "TUI_KEYBINDINGS",
    "Key",
    "KeyEventType",
    "KeyId",
    "Keybinding",
    "KeybindingConflict",
    "KeybindingDefinition",
    "KeybindingDefinitions",
    "KeybindingsConfig",
    "KeybindingsManager",
    "ModifierKey",
    "StdinBuffer",
    "StdinBufferEvent",
    "StdinBufferOptions",
    "decode_kitty_printable",
    "decode_printable_key",
    "get_keybindings",
    "is_key_release",
    "is_key_repeat",
    "is_kitty_protocol_active",
    "is_native_modifier_pressed",
    "matches_key",
    "parse_key",
    "set_keybindings",
    "set_kitty_protocol_active",
]

""".

Keyboard input matching for legacy terminal sequences and the Kitty keyboard
protocol (CSI-u), plus xterm ``modifyOtherKeys`` fallbacks, key parsing and
printable-key decoding.
"""

import os
import re
from dataclasses import dataclass
from typing import Final, Literal

KeyEventType = Literal["press", "repeat", "release"]

#: Canonical key identifier string, e.g. ``"ctrl+c"`` or ``"shift+enter"``.
KeyId = str

_MOD_SHIFT: Final = 1
_MOD_ALT: Final = 2
_MOD_CTRL: Final = 4
_MOD_SUPER: Final = 8
_LOCK_MASK: Final = 64 + 128  # Caps Lock + Num Lock

_CODEPOINT_ESCAPE: Final = 27
_CODEPOINT_TAB: Final = 9
_CODEPOINT_ENTER: Final = 13
_CODEPOINT_SPACE: Final = 32
_CODEPOINT_BACKSPACE: Final = 127
_CODEPOINT_KP_ENTER: Final = 57414  # Numpad Enter (Kitty protocol)

_ARROW_CODEPOINTS: Final[dict[str, int]] = {
    "up": -1,
    "down": -2,
    "right": -3,
    "left": -4,
}

_FUNCTIONAL_CODEPOINTS: Final[dict[str, int]] = {
    "delete": -10,
    "insert": -11,
    "pageUp": -12,
    "pageDown": -13,
    "home": -14,
    "end": -15,
}

SYMBOL_KEYS: Final[frozenset[str]] = frozenset(
    "`-=[]\\;',./!@#$%^&*()_+|~{}:<>?",
)

_KITTY_FUNCTIONAL_KEY_EQUIVALENTS: Final[dict[int, int]] = {
    57399: 48,  # KP_0 -> 0
    57400: 49,
    57401: 50,
    57402: 51,
    57403: 52,
    57404: 53,
    57405: 54,
    57406: 55,
    57407: 56,
    57408: 57,
    57409: 46,  # KP_DECIMAL -> .
    57410: 47,  # KP_DIVIDE -> /
    57411: 42,  # KP_MULTIPLY -> *
    57412: 45,  # KP_SUBTRACT -> -
    57413: 43,  # KP_ADD -> +
    57415: 61,  # KP_EQUAL -> =
    57416: 44,  # KP_SEPARATOR -> ,
    57417: _ARROW_CODEPOINTS["left"],
    57418: _ARROW_CODEPOINTS["right"],
    57419: _ARROW_CODEPOINTS["up"],
    57420: _ARROW_CODEPOINTS["down"],
    57421: _FUNCTIONAL_CODEPOINTS["pageUp"],
    57422: _FUNCTIONAL_CODEPOINTS["pageDown"],
    57423: _FUNCTIONAL_CODEPOINTS["home"],
    57424: _FUNCTIONAL_CODEPOINTS["end"],
    57425: _FUNCTIONAL_CODEPOINTS["insert"],
    57426: _FUNCTIONAL_CODEPOINTS["delete"],
}

_LEGACY_KEY_SEQUENCES: Final[dict[str, tuple[str, ...]]] = {
    "up": ("\x1b[A", "\x1bOA"),
    "down": ("\x1b[B", "\x1bOB"),
    "right": ("\x1b[C", "\x1bOC"),
    "left": ("\x1b[D", "\x1bOD"),
    "home": ("\x1b[H", "\x1bOH", "\x1b[1~", "\x1b[7~"),
    "end": ("\x1b[F", "\x1bOF", "\x1b[4~", "\x1b[8~"),
    "insert": ("\x1b[2~",),
    "delete": ("\x1b[3~",),
    "pageUp": ("\x1b[5~", "\x1b[[5~"),
    "pageDown": ("\x1b[6~", "\x1b[[6~"),
    "clear": ("\x1b[E", "\x1bOE"),
    "f1": ("\x1bOP", "\x1b[11~", "\x1b[[A"),
    "f2": ("\x1bOQ", "\x1b[12~", "\x1b[[B"),
    "f3": ("\x1bOR", "\x1b[13~", "\x1b[[C"),
    "f4": ("\x1bOS", "\x1b[14~", "\x1b[[D"),
    "f5": ("\x1b[15~", "\x1b[[E"),
    "f6": ("\x1b[17~",),
    "f7": ("\x1b[18~",),
    "f8": ("\x1b[19~",),
    "f9": ("\x1b[20~",),
    "f10": ("\x1b[21~",),
    "f11": ("\x1b[23~",),
    "f12": ("\x1b[24~",),
}

_LEGACY_SHIFT_SEQUENCES: Final[dict[str, tuple[str, ...]]] = {
    "up": ("\x1b[a",),
    "down": ("\x1b[b",),
    "right": ("\x1b[c",),
    "left": ("\x1b[d",),
    "clear": ("\x1b[e",),
    "insert": ("\x1b[2$",),
    "delete": ("\x1b[3$",),
    "pageUp": ("\x1b[5$",),
    "pageDown": ("\x1b[6$",),
    "home": ("\x1b[7$",),
    "end": ("\x1b[8$",),
}

_LEGACY_CTRL_SEQUENCES: Final[dict[str, tuple[str, ...]]] = {
    "up": ("\x1bOa",),
    "down": ("\x1bOb",),
    "right": ("\x1bOc",),
    "left": ("\x1bOd",),
    "clear": ("\x1bOe",),
    "insert": ("\x1b[2^",),
    "delete": ("\x1b[3^",),
    "pageUp": ("\x1b[5^",),
    "pageDown": ("\x1b[6^",),
    "home": ("\x1b[7^",),
    "end": ("\x1b[8^",),
}

_LEGACY_SEQUENCE_KEY_IDS: Final[dict[str, KeyId]] = {
    "\x1bOA": "up",
    "\x1bOB": "down",
    "\x1bOC": "right",
    "\x1bOD": "left",
    "\x1bOH": "home",
    "\x1bOF": "end",
    "\x1b[E": "clear",
    "\x1bOE": "clear",
    "\x1bOe": "ctrl+clear",
    "\x1b[e": "shift+clear",
    "\x1b[2~": "insert",
    "\x1b[2$": "shift+insert",
    "\x1b[2^": "ctrl+insert",
    "\x1b[3$": "shift+delete",
    "\x1b[3^": "ctrl+delete",
    "\x1b[[5~": "pageUp",
    "\x1b[[6~": "pageDown",
    "\x1b[a": "shift+up",
    "\x1b[b": "shift+down",
    "\x1b[c": "shift+right",
    "\x1b[d": "shift+left",
    "\x1bOa": "ctrl+up",
    "\x1bOb": "ctrl+down",
    "\x1bOc": "ctrl+right",
    "\x1bOd": "ctrl+left",
    "\x1b[5$": "shift+pageUp",
    "\x1b[6$": "shift+pageDown",
    "\x1b[7$": "shift+home",
    "\x1b[8$": "shift+end",
    "\x1b[5^": "ctrl+pageUp",
    "\x1b[6^": "ctrl+pageDown",
    "\x1b[7^": "ctrl+home",
    "\x1b[8^": "ctrl+end",
    "\x1bOP": "f1",
    "\x1bOQ": "f2",
    "\x1bOR": "f3",
    "\x1bOS": "f4",
    "\x1b[11~": "f1",
    "\x1b[12~": "f2",
    "\x1b[13~": "f3",
    "\x1b[14~": "f4",
    "\x1b[[A": "f1",
    "\x1b[[B": "f2",
    "\x1b[[C": "f3",
    "\x1b[[D": "f4",
    "\x1b[[E": "f5",
    "\x1b[15~": "f5",
    "\x1b[17~": "f6",
    "\x1b[18~": "f7",
    "\x1b[19~": "f8",
    "\x1b[20~": "f9",
    "\x1b[21~": "f10",
    "\x1b[23~": "f11",
    "\x1b[24~": "f12",
    "\x1bb": "alt+left",
    "\x1bf": "alt+right",
    "\x1bp": "alt+up",
    "\x1bn": "alt+down",
}

_FUNCTION_KEY_IDS: Final[frozenset[str]] = frozenset(
    f"f{number}" for number in range(1, 13)
)

_CSI_U_RE = re.compile(r"\x1b\[(\d+)(?::(\d*))?(?::(\d+))?(?:;(\d+))?(?::(\d+))?u")
_ARROW_RE = re.compile(r"\x1b\[1;(\d+)(?::(\d+))?([ABCD])")
_FUNC_RE = re.compile(r"\x1b\[(\d+)(?:;(\d+))?(?::(\d+))?~")
_HOME_END_RE = re.compile(r"\x1b\[1;(\d+)(?::(\d+))?([HF])")
_MODIFY_OTHER_KEYS_RE = re.compile(r"\x1b\[27;(\d+);(\d+)~")

_KITTY_PRINTABLE_ALLOWED_MODIFIERS: Final = _MOD_SHIFT | _LOCK_MASK


class Key:
    """Helper object for creating typed key identifiers.

    ``Key.ctrl("c")`` returns ``"ctrl+c"``; the result is a plain :data:`KeyId`
    and can be passed to :func:`matches_key` or used in keybindings.

    ``return`` is a Python keyword, so the upstream ``Key.return`` alias is
    spelled :attr:`return_`; the key id itself remains ``"return"``.
    """

    # Special keys
    escape = "escape"
    esc = "esc"
    enter = "enter"
    return_ = "return"
    tab = "tab"
    space = "space"
    backspace = "backspace"
    delete = "delete"
    insert = "insert"
    clear = "clear"
    home = "home"
    end = "end"
    page_up = "pageUp"
    page_down = "pageDown"
    up = "up"
    down = "down"
    left = "left"
    right = "right"
    f1 = "f1"
    f2 = "f2"
    f3 = "f3"
    f4 = "f4"
    f5 = "f5"
    f6 = "f6"
    f7 = "f7"
    f8 = "f8"
    f9 = "f9"
    f10 = "f10"
    f11 = "f11"
    f12 = "f12"

    # Symbol keys
    backtick = "`"
    hyphen = "-"
    equals = "="
    leftbracket = "["
    rightbracket = "]"
    backslash = "\\"
    semicolon = ";"
    quote = "'"
    comma = ","
    period = "."
    slash = "/"
    exclamation = "!"
    at = "@"
    hash = "#"
    dollar = "$"
    percent = "%"
    caret = "^"
    ampersand = "&"
    asterisk = "*"
    leftparen = "("
    rightparen = ")"
    underscore = "_"
    plus = "+"
    pipe = "|"
    tilde = "~"
    leftbrace = "{"
    rightbrace = "}"
    colon = ":"
    lessthan = "<"
    greaterthan = ">"
    question = "?"

    @staticmethod
    def ctrl(key: str) -> str:
        return f"ctrl+{key}"

    @staticmethod
    def shift(key: str) -> str:
        return f"shift+{key}"

    @staticmethod
    def alt(key: str) -> str:
        return f"alt+{key}"

    @staticmethod
    def super(key: str) -> str:
        return f"super+{key}"

    @staticmethod
    def ctrl_shift(key: str) -> str:
        return f"ctrl+shift+{key}"

    @staticmethod
    def shift_ctrl(key: str) -> str:
        return f"shift+ctrl+{key}"

    @staticmethod
    def ctrl_alt(key: str) -> str:
        return f"ctrl+alt+{key}"

    @staticmethod
    def alt_ctrl(key: str) -> str:
        return f"alt+ctrl+{key}"

    @staticmethod
    def shift_alt(key: str) -> str:
        return f"shift+alt+{key}"

    @staticmethod
    def alt_shift(key: str) -> str:
        return f"alt+shift+{key}"

    @staticmethod
    def ctrl_super(key: str) -> str:
        return f"ctrl+super+{key}"

    @staticmethod
    def super_ctrl(key: str) -> str:
        return f"super+ctrl+{key}"

    @staticmethod
    def shift_super(key: str) -> str:
        return f"shift+super+{key}"

    @staticmethod
    def super_shift(key: str) -> str:
        return f"super+shift+{key}"

    @staticmethod
    def alt_super(key: str) -> str:
        return f"alt+super+{key}"

    @staticmethod
    def super_alt(key: str) -> str:
        return f"super+alt+{key}"

    @staticmethod
    def ctrl_shift_alt(key: str) -> str:
        return f"ctrl+shift+alt+{key}"

    @staticmethod
    def ctrl_shift_super(key: str) -> str:
        return f"ctrl+shift+super+{key}"


# =============================================================================
# Global Kitty protocol state
# =============================================================================

_kitty_protocol_active = False


def set_kitty_protocol_active(active: bool) -> None:
    """Set the global Kitty keyboard protocol state."""
    global _kitty_protocol_active
    _kitty_protocol_active = active


def is_kitty_protocol_active() -> bool:
    """Return whether the Kitty keyboard protocol is active."""
    return _kitty_protocol_active


# =============================================================================
# Key event inspection
# =============================================================================


def is_key_release(data: str) -> bool:
    """Return whether ``data`` is a Kitty key-release event (flag 2)."""
    # Bracketed paste content can contain patterns like ":3F" (e.g. bluetooth
    # MAC addresses); never treat pasted data as a key event.
    if "\x1b[200~" in data:
        return False

    return any(
        marker in data
        for marker in (":3u", ":3~", ":3A", ":3B", ":3C", ":3D", ":3H", ":3F")
    )


def is_key_repeat(data: str) -> bool:
    """Return whether ``data`` is a Kitty key-repeat event (flag 2)."""
    if "\x1b[200~" in data:
        return False

    return any(
        marker in data
        for marker in (":2u", ":2~", ":2A", ":2B", ":2C", ":2D", ":2H", ":2F")
    )


# =============================================================================
# Parsing helpers
# =============================================================================


@dataclass(frozen=True, slots=True)
class _ParsedKittySequence:
    codepoint: int
    modifier: int
    base_layout_key: int | None = None


@dataclass(frozen=True, slots=True)
class _ParsedModifyOtherKeysSequence:
    codepoint: int
    modifier: int


@dataclass(frozen=True, slots=True)
class _ParsedKeyId:
    key: str
    ctrl: bool
    shift: bool
    alt: bool
    super: bool


def _kitty_functional_codepoint(codepoint: int) -> int:
    return _KITTY_FUNCTIONAL_KEY_EQUIVALENTS.get(codepoint, codepoint)


def _normalize_shifted_letter_identity_codepoint(codepoint: int, modifier: int) -> int:
    effective_modifier = modifier & ~_LOCK_MASK
    if effective_modifier & _MOD_SHIFT and 65 <= codepoint <= 90:
        return codepoint + 32
    return codepoint


def _char_from_codepoint(codepoint: int) -> str | None:
    if codepoint < 0 or codepoint > 0x10FFFF:
        return None
    return chr(codepoint)


def _parse_kitty_sequence(data: str) -> _ParsedKittySequence | None:
    # CSI u format with alternate keys (flag 4):
    #   ESC [ codepoint [:shifted[:base]] [;modifier[:event]] u
    match = _CSI_U_RE.fullmatch(data)
    if match is not None:
        codepoint = int(match.group(1))
        base_raw = match.group(3)
        mod_raw = match.group(4)
        mod_value = int(mod_raw) if mod_raw else 1
        return _ParsedKittySequence(
            codepoint=codepoint,
            modifier=mod_value - 1,
            base_layout_key=int(base_raw) if base_raw else None,
        )

    # Arrow keys with modifier: ESC [ 1 ; mod [:event] A/B/C/D
    match = _ARROW_RE.fullmatch(data)
    if match is not None:
        codepoint = {
            "A": _ARROW_CODEPOINTS["up"],
            "B": _ARROW_CODEPOINTS["down"],
            "C": _ARROW_CODEPOINTS["right"],
            "D": _ARROW_CODEPOINTS["left"],
        }[match.group(3)]
        return _ParsedKittySequence(
            codepoint=codepoint, modifier=int(match.group(1)) - 1
        )

    # Functional keys: ESC [ num [;mod[:event]] ~
    match = _FUNC_RE.fullmatch(data)
    if match is not None:
        key_num = int(match.group(1))
        mod_raw = match.group(2)
        mod_value = int(mod_raw) if mod_raw else 1
        func_codepoint = {
            2: _FUNCTIONAL_CODEPOINTS["insert"],
            3: _FUNCTIONAL_CODEPOINTS["delete"],
            5: _FUNCTIONAL_CODEPOINTS["pageUp"],
            6: _FUNCTIONAL_CODEPOINTS["pageDown"],
            7: _FUNCTIONAL_CODEPOINTS["home"],
            8: _FUNCTIONAL_CODEPOINTS["end"],
        }.get(key_num)
        if func_codepoint is not None:
            return _ParsedKittySequence(
                codepoint=func_codepoint, modifier=mod_value - 1
            )

    # Home/End with modifier: ESC [ 1 ; mod [:event] H/F
    match = _HOME_END_RE.fullmatch(data)
    if match is not None:
        codepoint = (
            _FUNCTIONAL_CODEPOINTS["home"]
            if match.group(3) == "H"
            else _FUNCTIONAL_CODEPOINTS["end"]
        )
        return _ParsedKittySequence(
            codepoint=codepoint, modifier=int(match.group(1)) - 1
        )

    return None


def _parse_modify_other_keys_sequence(
    data: str,
) -> _ParsedModifyOtherKeysSequence | None:
    match = _MODIFY_OTHER_KEYS_RE.fullmatch(data)
    if match is None:
        return None
    return _ParsedModifyOtherKeysSequence(
        codepoint=int(match.group(2)),
        modifier=int(match.group(1)) - 1,
    )


def _matches_kitty_sequence(
    data: str, expected_codepoint: int, expected_modifier: int
) -> bool:
    parsed = _parse_kitty_sequence(data)
    if parsed is None:
        return False

    if (parsed.modifier & ~_LOCK_MASK) != (expected_modifier & ~_LOCK_MASK):
        return False

    normalized_codepoint = _normalize_shifted_letter_identity_codepoint(
        _kitty_functional_codepoint(parsed.codepoint), parsed.modifier
    )
    normalized_expected = _normalize_shifted_letter_identity_codepoint(
        _kitty_functional_codepoint(expected_codepoint), expected_modifier
    )
    if normalized_codepoint == normalized_expected:
        return True

    # Alternate match: use the base layout key for non-Latin keyboard layouts.
    # Only fall back when the codepoint is not already a recognized Latin letter
    # or symbol; those are authoritative regardless of physical key position, so
    # remapped layouts (Dvorak, Colemak, xremap, ...) cannot cause false matches.
    if (
        parsed.base_layout_key is not None
        and parsed.base_layout_key == expected_codepoint
    ):
        codepoint = normalized_codepoint
        is_latin_letter = 97 <= codepoint <= 122
        char = _char_from_codepoint(codepoint)
        is_known_symbol = char is not None and char in SYMBOL_KEYS
        if not is_latin_letter and not is_known_symbol:
            return True

    return False


def _matches_modify_other_keys(
    data: str, expected_keycode: int, expected_modifier: int
) -> bool:
    parsed = _parse_modify_other_keys_sequence(data)
    if parsed is None:
        return False
    return parsed.codepoint == expected_keycode and parsed.modifier == expected_modifier


def _matches_printable_modify_other_keys(
    data: str, expected_keycode: int, expected_modifier: int
) -> bool:
    if expected_modifier == 0:
        return False
    parsed = _parse_modify_other_keys_sequence(data)
    if parsed is None or parsed.modifier != expected_modifier:
        return False
    return _normalize_shifted_letter_identity_codepoint(
        parsed.codepoint, parsed.modifier
    ) == _normalize_shifted_letter_identity_codepoint(
        expected_keycode, expected_modifier
    )


def _is_windows_terminal_session() -> bool:
    return (
        bool(os.environ.get("WT_SESSION"))
        and not os.environ.get("SSH_CONNECTION")
        and not os.environ.get("SSH_CLIENT")
        and not os.environ.get("SSH_TTY")
    )


def _matches_raw_backspace(data: str, expected_modifier: int) -> bool:
    """Match raw 0x7f/0x08 backspace bytes.

    Raw 0x08 (BS) is ambiguous in legacy terminals: Windows Terminal uses it for
    Ctrl+Backspace, while some legacy terminals and tmux send it for Backspace.
    """
    if data == "\x7f":
        return expected_modifier == 0
    if data != "\x08":
        return False
    if _is_windows_terminal_session():
        return expected_modifier == _MOD_CTRL
    return expected_modifier == 0


def _raw_ctrl_char(key: str) -> str | None:
    """Control character for a key, using ``code & 0x1f``."""
    char = key.lower()
    if len(char) != 1:
        return None
    code = ord(char)
    if 97 <= code <= 122 or char in "[\\]_":
        return chr(code & 0x1F)
    if char == "-":
        # Ctrl+- and Ctrl+_ share a physical key on US keyboards.
        return chr(31)
    return None


def _is_digit_key(key: str) -> bool:
    return len(key) == 1 and "0" <= key <= "9"


def _parse_key_id(key_id: str) -> _ParsedKeyId | None:
    parts = key_id.lower().split("+")
    key = parts[-1]
    if not key:
        return None
    return _ParsedKeyId(
        key=key,
        ctrl="ctrl" in parts,
        shift="shift" in parts,
        alt="alt" in parts,
        super="super" in parts,
    )


def _matches_legacy_sequence(data: str, sequences: tuple[str, ...]) -> bool:
    return data in sequences


def _matches_legacy_modifier_sequence(data: str, key: str, modifier: int) -> bool:
    if modifier == _MOD_SHIFT:
        sequences = _LEGACY_SHIFT_SEQUENCES.get(key)
        return sequences is not None and data in sequences
    if modifier == _MOD_CTRL:
        sequences = _LEGACY_CTRL_SEQUENCES.get(key)
        return sequences is not None and data in sequences
    return False


def _format_key_name_with_modifiers(key_name: str, modifier: int) -> str | None:
    effective_modifier = modifier & ~_LOCK_MASK
    supported = _MOD_SHIFT | _MOD_CTRL | _MOD_ALT | _MOD_SUPER
    if effective_modifier & ~supported:
        return None
    modifiers: list[str] = []
    if effective_modifier & _MOD_SHIFT:
        modifiers.append("shift")
    if effective_modifier & _MOD_CTRL:
        modifiers.append("ctrl")
    if effective_modifier & _MOD_ALT:
        modifiers.append("alt")
    if effective_modifier & _MOD_SUPER:
        modifiers.append("super")
    return f"{'+'.join(modifiers)}+{key_name}" if modifiers else key_name


# =============================================================================
# Key matching
# =============================================================================


def matches_key(data: str, key_id: KeyId) -> bool:
    """Match raw terminal input against a key identifier such as ``"ctrl+c"``."""
    parsed = _parse_key_id(key_id)
    if parsed is None:
        return False

    key = parsed.key
    modifier = 0
    if parsed.shift:
        modifier |= _MOD_SHIFT
    if parsed.alt:
        modifier |= _MOD_ALT
    if parsed.ctrl:
        modifier |= _MOD_CTRL
    if parsed.super:
        modifier |= _MOD_SUPER

    if key in ("escape", "esc"):
        if modifier != 0:
            return False
        return (
            data == "\x1b"
            or _matches_kitty_sequence(data, _CODEPOINT_ESCAPE, 0)
            or _matches_modify_other_keys(data, _CODEPOINT_ESCAPE, 0)
        )

    if key == "space":
        if not _kitty_protocol_active:
            if modifier == _MOD_CTRL and data == "\x00":
                return True
            if modifier == _MOD_ALT and data == "\x1b ":
                return True
        if modifier == 0:
            return (
                data == " "
                or _matches_kitty_sequence(data, _CODEPOINT_SPACE, 0)
                or _matches_modify_other_keys(data, _CODEPOINT_SPACE, 0)
            )
        return _matches_kitty_sequence(
            data, _CODEPOINT_SPACE, modifier
        ) or _matches_modify_other_keys(data, _CODEPOINT_SPACE, modifier)

    if key == "tab":
        if modifier == _MOD_SHIFT:
            return (
                data == "\x1b[Z"
                or _matches_kitty_sequence(data, _CODEPOINT_TAB, _MOD_SHIFT)
                or _matches_modify_other_keys(data, _CODEPOINT_TAB, _MOD_SHIFT)
            )
        if modifier == 0:
            return data == "\t" or _matches_kitty_sequence(data, _CODEPOINT_TAB, 0)
        return _matches_kitty_sequence(
            data, _CODEPOINT_TAB, modifier
        ) or _matches_modify_other_keys(data, _CODEPOINT_TAB, modifier)

    if key in ("enter", "return"):
        if modifier == _MOD_SHIFT:
            if _matches_kitty_sequence(
                data, _CODEPOINT_ENTER, _MOD_SHIFT
            ) or _matches_kitty_sequence(data, _CODEPOINT_KP_ENTER, _MOD_SHIFT):
                return True
            if _matches_modify_other_keys(data, _CODEPOINT_ENTER, _MOD_SHIFT):
                return True
            # When Kitty protocol is active, legacy sequences are custom terminal
            # mappings: \x1b\r (Kitty "map shift+enter send_text all \e\r") and
            # \n (Ghostty "keybind = shift+enter=text:\n").
            if _kitty_protocol_active:
                return data == "\x1b\r" or data == "\n"
            return False
        if modifier == _MOD_ALT:
            if _matches_kitty_sequence(
                data, _CODEPOINT_ENTER, _MOD_ALT
            ) or _matches_kitty_sequence(data, _CODEPOINT_KP_ENTER, _MOD_ALT):
                return True
            if _matches_modify_other_keys(data, _CODEPOINT_ENTER, _MOD_ALT):
                return True
            # \x1b\r is alt+enter only in legacy mode; with Kitty active,
            # alt+enter arrives as a CSI-u sequence.
            if not _kitty_protocol_active:
                return data == "\x1b\r"
            return False
        if modifier == 0:
            return (
                data == "\r"
                or (not _kitty_protocol_active and data == "\n")
                or data == "\x1bOM"  # SS3 M (numpad enter in some terminals)
                or _matches_kitty_sequence(data, _CODEPOINT_ENTER, 0)
                or _matches_kitty_sequence(data, _CODEPOINT_KP_ENTER, 0)
            )
        return (
            _matches_kitty_sequence(data, _CODEPOINT_ENTER, modifier)
            or _matches_kitty_sequence(data, _CODEPOINT_KP_ENTER, modifier)
            or _matches_modify_other_keys(data, _CODEPOINT_ENTER, modifier)
        )

    if key == "backspace":
        if modifier == _MOD_ALT:
            if data == "\x1b\x7f" or data == "\x1b\b":
                return True
            return _matches_kitty_sequence(
                data, _CODEPOINT_BACKSPACE, _MOD_ALT
            ) or _matches_modify_other_keys(data, _CODEPOINT_BACKSPACE, _MOD_ALT)
        if modifier == _MOD_CTRL:
            if _matches_raw_backspace(data, _MOD_CTRL):
                return True
            return _matches_kitty_sequence(
                data, _CODEPOINT_BACKSPACE, _MOD_CTRL
            ) or _matches_modify_other_keys(data, _CODEPOINT_BACKSPACE, _MOD_CTRL)
        if modifier == 0:
            return (
                _matches_raw_backspace(data, 0)
                or _matches_kitty_sequence(data, _CODEPOINT_BACKSPACE, 0)
                or _matches_modify_other_keys(data, _CODEPOINT_BACKSPACE, 0)
            )
        return _matches_kitty_sequence(
            data, _CODEPOINT_BACKSPACE, modifier
        ) or _matches_modify_other_keys(data, _CODEPOINT_BACKSPACE, modifier)

    if key in ("insert", "delete", "home", "end", "pageup", "pagedown"):
        codepoint_key = {"pageup": "pageUp", "pagedown": "pageDown"}.get(key, key)
        codepoint = _FUNCTIONAL_CODEPOINTS[codepoint_key]
        if modifier == 0:
            return _matches_legacy_sequence(
                data, _LEGACY_KEY_SEQUENCES[codepoint_key]
            ) or _matches_kitty_sequence(data, codepoint, 0)
        if _matches_legacy_modifier_sequence(data, codepoint_key, modifier):
            return True
        return _matches_kitty_sequence(data, codepoint, modifier)

    if key == "clear":
        if modifier == 0:
            return _matches_legacy_sequence(data, _LEGACY_KEY_SEQUENCES["clear"])
        return _matches_legacy_modifier_sequence(data, "clear", modifier)

    if key in ("up", "down", "left", "right"):
        codepoint = _ARROW_CODEPOINTS[key]
        if modifier == _MOD_ALT:
            if key == "up":
                return data == "\x1bp" or _matches_kitty_sequence(
                    data, codepoint, _MOD_ALT
                )
            if key == "down":
                return data == "\x1bn" or _matches_kitty_sequence(
                    data, codepoint, _MOD_ALT
                )
            if key == "left":
                return (
                    data == "\x1b[1;3D"
                    or (not _kitty_protocol_active and data == "\x1bB")
                    or data == "\x1bb"
                    or _matches_kitty_sequence(data, codepoint, _MOD_ALT)
                )
            return (
                data == "\x1b[1;3C"
                or (not _kitty_protocol_active and data == "\x1bF")
                or data == "\x1bf"
                or _matches_kitty_sequence(data, codepoint, _MOD_ALT)
            )
        if modifier == _MOD_CTRL:
            if key == "left":
                return (
                    data == "\x1b[1;5D"
                    or _matches_legacy_modifier_sequence(data, key, _MOD_CTRL)
                    or _matches_kitty_sequence(data, codepoint, _MOD_CTRL)
                )
            if key == "right":
                return (
                    data == "\x1b[1;5C"
                    or _matches_legacy_modifier_sequence(data, key, _MOD_CTRL)
                    or _matches_kitty_sequence(data, codepoint, _MOD_CTRL)
                )
        if modifier == 0:
            return _matches_legacy_sequence(
                data, _LEGACY_KEY_SEQUENCES[key]
            ) or _matches_kitty_sequence(data, codepoint, 0)
        if _matches_legacy_modifier_sequence(data, key, modifier):
            return True
        return _matches_kitty_sequence(data, codepoint, modifier)

    if key in _FUNCTION_KEY_IDS:
        if modifier != 0:
            return False
        return _matches_legacy_sequence(data, _LEGACY_KEY_SEQUENCES[key])

    # Single letter/digit/symbol keys.
    if len(key) == 1 and (
        "a" <= key <= "z" or _is_digit_key(key) or key in SYMBOL_KEYS
    ):
        codepoint = ord(key)
        raw_ctrl = _raw_ctrl_char(key)
        is_letter = "a" <= key <= "z"
        is_digit = _is_digit_key(key)

        # Legacy ctrl+alt+key is ESC followed by the control character. If it does
        # not match, continue so tmux CSI-u/modifyOtherKeys still match.
        if (
            modifier == (_MOD_CTRL | _MOD_ALT)
            and not _kitty_protocol_active
            and raw_ctrl is not None
            and data == f"\x1b{raw_ctrl}"
        ):
            return True

        # Legacy alt+letter/digit is ESC followed by the key.
        if (
            modifier == _MOD_ALT
            and not _kitty_protocol_active
            and (is_letter or is_digit)
            and data == f"\x1b{key}"
        ):
            return True

        if modifier == _MOD_CTRL:
            if raw_ctrl is not None and data == raw_ctrl:
                return True
            return _matches_kitty_sequence(
                data, codepoint, _MOD_CTRL
            ) or _matches_printable_modify_other_keys(data, codepoint, _MOD_CTRL)

        if modifier == _MOD_SHIFT | _MOD_CTRL:
            return _matches_kitty_sequence(
                data, codepoint, _MOD_SHIFT | _MOD_CTRL
            ) or _matches_printable_modify_other_keys(
                data, codepoint, _MOD_SHIFT | _MOD_CTRL
            )

        if modifier == _MOD_SHIFT:
            if is_letter and data == key.upper():
                return True
            return _matches_kitty_sequence(
                data, codepoint, _MOD_SHIFT
            ) or _matches_printable_modify_other_keys(data, codepoint, _MOD_SHIFT)

        if modifier != 0:
            return _matches_kitty_sequence(
                data, codepoint, modifier
            ) or _matches_printable_modify_other_keys(data, codepoint, modifier)

        # Raw character and Kitty sequence (Kitty needed for release events).
        return data == key or _matches_kitty_sequence(data, codepoint, 0)

    return False


def _format_parsed_key(
    codepoint: int, modifier: int, base_layout_key: int | None = None
) -> str | None:
    normalized_codepoint = _kitty_functional_codepoint(codepoint)
    identity_codepoint = _normalize_shifted_letter_identity_codepoint(
        normalized_codepoint, modifier
    )

    # Base layout keys are only used when the codepoint is not a recognized Latin
    # letter, digit, or symbol; those are authoritative regardless of physical
    # key position (remapped layouts must not rename them).
    is_latin_letter = 97 <= identity_codepoint <= 122
    is_digit = 48 <= identity_codepoint <= 57
    identity_char = _char_from_codepoint(identity_codepoint)
    is_known_symbol = identity_char is not None and identity_char in SYMBOL_KEYS
    effective_codepoint = (
        identity_codepoint
        if is_latin_letter or is_digit or is_known_symbol
        else (base_layout_key if base_layout_key is not None else identity_codepoint)
    )

    key_name: str | None = None
    if effective_codepoint == _CODEPOINT_ESCAPE:
        key_name = "escape"
    elif effective_codepoint == _CODEPOINT_TAB:
        key_name = "tab"
    elif effective_codepoint in (_CODEPOINT_ENTER, _CODEPOINT_KP_ENTER):
        key_name = "enter"
    elif effective_codepoint == _CODEPOINT_SPACE:
        key_name = "space"
    elif effective_codepoint == _CODEPOINT_BACKSPACE:
        key_name = "backspace"
    elif effective_codepoint == _FUNCTIONAL_CODEPOINTS["delete"]:
        key_name = "delete"
    elif effective_codepoint == _FUNCTIONAL_CODEPOINTS["insert"]:
        key_name = "insert"
    elif effective_codepoint == _FUNCTIONAL_CODEPOINTS["home"]:
        key_name = "home"
    elif effective_codepoint == _FUNCTIONAL_CODEPOINTS["end"]:
        key_name = "end"
    elif effective_codepoint == _FUNCTIONAL_CODEPOINTS["pageUp"]:
        key_name = "pageUp"
    elif effective_codepoint == _FUNCTIONAL_CODEPOINTS["pageDown"]:
        key_name = "pageDown"
    elif effective_codepoint == _ARROW_CODEPOINTS["up"]:
        key_name = "up"
    elif effective_codepoint == _ARROW_CODEPOINTS["down"]:
        key_name = "down"
    elif effective_codepoint == _ARROW_CODEPOINTS["left"]:
        key_name = "left"
    elif effective_codepoint == _ARROW_CODEPOINTS["right"]:
        key_name = "right"
    else:
        char = _char_from_codepoint(effective_codepoint)
        if char is not None and (
            48 <= effective_codepoint <= 57
            or 97 <= effective_codepoint <= 122
            or char in SYMBOL_KEYS
        ):
            key_name = char

    if key_name is None:
        return None
    return _format_key_name_with_modifiers(key_name, modifier)


def parse_key(data: str) -> KeyId | None:
    """Parse raw terminal input and return its key identifier, if recognized."""
    kitty = _parse_kitty_sequence(data)
    if kitty is not None:
        return _format_parsed_key(
            kitty.codepoint, kitty.modifier, kitty.base_layout_key
        )

    modify_other_keys = _parse_modify_other_keys_sequence(data)
    if modify_other_keys is not None:
        return _format_parsed_key(
            modify_other_keys.codepoint, modify_other_keys.modifier
        )

    # Mode-aware legacy sequences. With Kitty active, ambiguous sequences are
    # custom terminal mappings: \x1b\r = shift+enter (Kitty), \n = shift+enter
    # (Ghostty).
    if _kitty_protocol_active and data in ("\x1b\r", "\n"):
        return "shift+enter"

    legacy_key_id = _LEGACY_SEQUENCE_KEY_IDS.get(data)
    if legacy_key_id is not None:
        return legacy_key_id

    if data == "\x1b":
        return "escape"
    if data == "\x1c":
        return "ctrl+\\"
    if data == "\x1d":
        return "ctrl+]"
    if data == "\x1f":
        return "ctrl+-"
    if data == "\x1b\x1b":
        return "ctrl+alt+["
    if data == "\x1b\x1c":
        return "ctrl+alt+\\"
    if data == "\x1b\x1d":
        return "ctrl+alt+]"
    if data == "\x1b\x1f":
        return "ctrl+alt+-"
    if data == "\t":
        return "tab"
    if (
        data == "\r"
        or (not _kitty_protocol_active and data == "\n")
        or data == "\x1bOM"
    ):
        return "enter"
    if data == "\x00":
        return "ctrl+space"
    if data == " ":
        return "space"
    if data == "\x7f":
        return "backspace"
    if data == "\x08":
        return "ctrl+backspace" if _is_windows_terminal_session() else "backspace"
    if data == "\x1b[Z":
        return "shift+tab"
    if not _kitty_protocol_active and data == "\x1b\r":
        return "alt+enter"
    if not _kitty_protocol_active and data == "\x1b ":
        return "alt+space"
    if data == "\x1b\x7f" or data == "\x1b\b":
        return "alt+backspace"
    if not _kitty_protocol_active and data == "\x1bB":
        return "alt+left"
    if not _kitty_protocol_active and data == "\x1bF":
        return "alt+right"
    if not _kitty_protocol_active and len(data) == 2 and data[0] == "\x1b":
        code = ord(data[1])
        if 1 <= code <= 26:
            return f"ctrl+alt+{chr(code + 96)}"
        if 97 <= code <= 122 or 48 <= code <= 57:
            return f"alt+{data[1]}"
    if data == "\x1b[A":
        return "up"
    if data == "\x1b[B":
        return "down"
    if data == "\x1b[C":
        return "right"
    if data == "\x1b[D":
        return "left"
    if data == "\x1b[H" or data == "\x1bOH":
        return "home"
    if data == "\x1b[F" or data == "\x1bOF":
        return "end"
    if data == "\x1b[3~":
        return "delete"
    if data == "\x1b[5~":
        return "pageUp"
    if data == "\x1b[6~":
        return "pageDown"

    if len(data) == 1:
        code = ord(data)
        if 1 <= code <= 26:
            return f"ctrl+{chr(code + 96)}"
        if 32 <= code <= 126:
            return data

    return None


# =============================================================================
# Kitty CSI-u printable decoding
# =============================================================================


def decode_kitty_printable(data: str) -> str | None:
    """Decode a Kitty CSI-u sequence into the printable character it encodes."""
    match = _CSI_U_RE.fullmatch(data)
    if match is None:
        return None

    codepoint = int(match.group(1))
    shifted_raw = match.group(2)
    shifted_key = int(shifted_raw) if shifted_raw else None
    mod_raw = match.group(4)
    mod_value = int(mod_raw) if mod_raw else 1
    modifier = mod_value - 1

    # Only plain or Shift-modified text keys are printable here; Ctrl/Alt/Super
    # are handled by keybinding matching instead.
    if modifier & ~_KITTY_PRINTABLE_ALLOWED_MODIFIERS:
        return None
    if modifier & (_MOD_ALT | _MOD_CTRL):
        return None

    effective_codepoint = codepoint
    if modifier & _MOD_SHIFT and shifted_key is not None:
        effective_codepoint = shifted_key
    effective_codepoint = _kitty_functional_codepoint(effective_codepoint)
    if effective_codepoint < 32:
        return None
    return _char_from_codepoint(effective_codepoint)


def _decode_modify_other_keys_printable(data: str) -> str | None:
    parsed = _parse_modify_other_keys_sequence(data)
    if parsed is None:
        return None
    modifier = parsed.modifier & ~_LOCK_MASK
    if modifier & ~_MOD_SHIFT:
        return None
    if parsed.codepoint < 32:
        return None
    return _char_from_codepoint(parsed.codepoint)


def decode_printable_key(data: str) -> str | None:
    """Decode a Kitty CSI-u or xterm ``modifyOtherKeys`` printable character."""
    kitty = decode_kitty_printable(data)
    if kitty is not None:
        return kitty
    return _decode_modify_other_keys_printable(data)

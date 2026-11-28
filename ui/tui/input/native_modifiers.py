"""Detect modifier keys held during the current input event."""

import ctypes
import sys
from collections.abc import Callable
from typing import Final, Literal

ModifierKey = Literal["shift", "command", "control", "option"]

_COREGRAPHICS_FRAMEWORK: Final = (
    "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
)

# CGEventSourceStateID.kCGEventSourceStateCombinedSessionState
_CG_EVENT_SOURCE_STATE_COMBINED_SESSION: Final = 0

# CGEventFlags masks.
_MODIFIER_MASKS: Final[dict[str, int]] = {
    "shift": 0x00020000,  # kCGEventFlagMaskShift
    "command": 0x00100000,  # kCGEventFlagMaskCommand
    "control": 0x00040000,  # kCGEventFlagMaskControl
    "option": 0x00080000,  # kCGEventFlagMaskAlternate
}

_helper_loaded = False
_helper: Callable[[str], bool] | None = None


def _create_darwin_helper() -> Callable[[str], bool] | None:
    """Bind ``CGEventSourceFlagsState`` via ctypes, or return ``None``."""
    if sys.platform != "darwin":
        return None

    try:
        core_graphics = ctypes.CDLL(_COREGRAPHICS_FRAMEWORK)
    except OSError:
        return None

    try:
        flags_state = core_graphics.CGEventSourceFlagsState
    except AttributeError:
        return None

    flags_state.argtypes = [ctypes.c_uint32]
    flags_state.restype = ctypes.c_uint64

    def is_modifier_pressed(name: str) -> bool:
        mask = _MODIFIER_MASKS.get(name)
        if mask is None:
            return False
        flags = flags_state(_CG_EVENT_SOURCE_STATE_COMBINED_SESSION)
        return bool(flags & mask)

    return is_modifier_pressed


def _load_native_modifiers_helper() -> Callable[[str], bool] | None:
    global _helper_loaded, _helper
    if _helper_loaded:
        return _helper
    _helper_loaded = True
    _helper = _create_darwin_helper()
    return _helper


def is_native_modifier_pressed(key: ModifierKey) -> bool:
    """Return whether ``key`` is currently held down, if that can be detected."""
    helper = _load_native_modifiers_helper()
    if helper is None:
        return False
    try:
        return helper(key) is True
    except Exception:  # noqa: BLE001 - a native probe must never break input
        return False

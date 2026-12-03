"""快捷键提示文本格式化。"""

import sys
from typing import NotRequired, TypedDict

from coding_agent.modes.interactive.theme.theme import theme
from ui.tui import KeyId, get_keybindings
from ui.tui.terminal import mouse_reporting_enabled


class KeyTextFormatOptions(TypedDict):
    capitalize: NotRequired[bool]


def format_key_part(part: str, options: KeyTextFormatOptions) -> str:
    """格式化组合键中的单个部分。"""
    display_part = (
        "option" if sys.platform == "darwin" and part.lower() == "alt" else part
    )
    if options.get("capitalize"):
        return display_part[:1].upper() + display_part[1:]
    return display_part


def format_key_text(key: str, options: KeyTextFormatOptions | None = None) -> str:
    """把按键字符串格式化为可展示文本。"""
    resolved_options: KeyTextFormatOptions = options or {}

    def format_part(part: str) -> str:
        return "+".join(
            format_key_part(piece, resolved_options) for piece in part.split("+")
        )

    return "/".join(format_part(k) for k in key.split("/"))


def format_keys(keys: list[KeyId], options: KeyTextFormatOptions | None = None) -> str:
    """把多个按键格式化为以 ``/`` 分隔的文本。"""
    options = options or {}
    if not keys:
        return ""
    return format_key_text("/".join(keys), options)


def key_text(keybinding: str) -> str:
    """返回快捷键绑定对应的展示文本。"""
    return format_keys(get_keybindings().get_keys(keybinding))


def key_display_text(keybinding: str) -> str:
    """返回首字母大写的快捷键展示文本。"""
    return format_keys(get_keybindings().get_keys(keybinding), {"capitalize": True})


def key_hint(keybinding: str, description: str) -> str:
    """返回“快捷键 + 说明”的样式化提示。"""
    return theme.fg("dim", key_text(keybinding)) + theme.fg("muted", f" {description}")


def expand_hint(description: str) -> str:
    """Format the keyboard and mouse hint for expandable blocks."""
    mouse = " or double-click" if mouse_reporting_enabled() else ""
    return theme.fg("dim", key_text("app.tools.expand")) + theme.fg(
        "muted", f"{mouse} {description}"
    )


def raw_key_hint(key: str, description: str) -> str:
    """返回未经 keybinding 查找的按键提示。"""
    return theme.fg("dim", format_key_text(key)) + theme.fg("muted", f" {description}")

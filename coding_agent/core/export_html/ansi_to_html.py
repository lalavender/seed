"""把 ANSI 文本转换为带内联样式的 HTML。"""

import re
from typing import TypedDict

ANSI_COLORS = [
    "#000000",
    "#800000",
    "#008000",
    "#808000",
    "#000080",
    "#800080",
    "#008080",
    "#c0c0c0",
    "#808080",
    "#ff0000",
    "#00ff00",
    "#ffff00",
    "#0000ff",
    "#ff00ff",
    "#00ffff",
    "#ffffff",
]

_ANSI_REGEX = re.compile(r"\x1b\[([\d;]*)m")


class TextStyle(TypedDict):
    fg: str | None
    bg: str | None
    bold: bool
    dim: bool
    italic: bool
    underline: bool


def color256_to_hex(index: int) -> str:
    """Convert a 256-color index to hex."""
    if index < 16:
        return ANSI_COLORS[index]

    if index < 232:
        cube_index = index - 16
        r = cube_index // 36
        g = (cube_index % 36) // 6
        b = cube_index % 6

        def to_component(n: int) -> int:
            return 0 if n == 0 else 55 + n * 40

        def to_hex(n: int) -> str:
            return f"{to_component(n):02x}"

        return f"#{to_hex(r)}{to_hex(g)}{to_hex(b)}"

    gray = 8 + (index - 232) * 10
    gray_hex = f"{gray:02x}"
    return f"#{gray_hex}{gray_hex}{gray_hex}"


def escape_html(text: str) -> str:
    """转义 HTML 特殊字符。"""
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#039;")
    )


def create_empty_style() -> TextStyle:
    """返回全空的文本样式。"""
    return {
        "fg": None,
        "bg": None,
        "bold": False,
        "dim": False,
        "italic": False,
        "underline": False,
    }


def style_to_inline_css(style: TextStyle) -> str:
    """把文本样式转换为内联 CSS 声明。"""
    parts: list[str] = []
    if style["fg"]:
        parts.append(f"color:{style['fg']}")
    if style["bg"]:
        parts.append(f"background-color:{style['bg']}")
    if style["bold"]:
        parts.append("font-weight:bold")
    if style["dim"]:
        parts.append("opacity:0.6")
    if style["italic"]:
        parts.append("font-style:italic")
    if style["underline"]:
        parts.append("text-decoration:underline")
    return ";".join(parts)


def has_style(style: TextStyle) -> bool:
    """判断样式是否会改变渲染结果。"""
    return bool(
        style["fg"] is not None
        or style["bg"] is not None
        or style["bold"]
        or style["dim"]
        or style["italic"]
        or style["underline"]
    )


def apply_sgr_code(params: list[int], style: TextStyle) -> None:
    """Parse ANSI SGR parameters and mutate ``style``."""
    index = 0
    while index < len(params):
        code = params[index]

        if code == 0:
            style["fg"] = None
            style["bg"] = None
            style["bold"] = False
            style["dim"] = False
            style["italic"] = False
            style["underline"] = False
        elif code == 1:
            style["bold"] = True
        elif code == 2:
            style["dim"] = True
        elif code == 3:
            style["italic"] = True
        elif code == 4:
            style["underline"] = True
        elif code == 22:
            style["bold"] = False
            style["dim"] = False
        elif code == 23:
            style["italic"] = False
        elif code == 24:
            style["underline"] = False
        elif 30 <= code <= 37:
            style["fg"] = ANSI_COLORS[code - 30]
        elif code == 38:
            if (
                index + 1 < len(params)
                and params[index + 1] == 5
                and len(params) > index + 2
            ):
                style["fg"] = color256_to_hex(params[index + 2])
                index += 2
            elif (
                index + 1 < len(params)
                and params[index + 1] == 2
                and len(params) > index + 4
            ):
                style["fg"] = (
                    f"rgb({params[index + 2]},{params[index + 3]},{params[index + 4]})"
                )
                index += 4
        elif code == 39:
            style["fg"] = None
        elif 40 <= code <= 47:
            style["bg"] = ANSI_COLORS[code - 40]
        elif code == 48:
            if (
                index + 1 < len(params)
                and params[index + 1] == 5
                and len(params) > index + 2
            ):
                style["bg"] = color256_to_hex(params[index + 2])
                index += 2
            elif (
                index + 1 < len(params)
                and params[index + 1] == 2
                and len(params) > index + 4
            ):
                style["bg"] = (
                    f"rgb({params[index + 2]},{params[index + 3]},{params[index + 4]})"
                )
                index += 4
        elif code == 49:
            style["bg"] = None
        elif 90 <= code <= 97:
            style["fg"] = ANSI_COLORS[code - 90 + 8]
        elif 100 <= code <= 107:
            style["bg"] = ANSI_COLORS[code - 100 + 8]

        index += 1


def ansi_to_html(text: str) -> str:
    """把 ANSI 文本转换为带内联样式的 HTML。"""
    style = create_empty_style()
    result = ""
    last_index = 0
    in_span = False

    for match in _ANSI_REGEX.finditer(text):
        before_text = text[last_index : match.start()]
        if before_text:
            result += escape_html(before_text)

        param_str = match.group(1)
        params = (
            [int(value) or 0 for value in param_str.split(";")] if param_str else [0]
        )

        if in_span:
            result += "</span>"
            in_span = False

        apply_sgr_code(params, style)

        if has_style(style):
            result += f'<span style="{style_to_inline_css(style)}">'
            in_span = True

        last_index = match.end()

    remaining_text = text[last_index:]
    if remaining_text:
        result += escape_html(remaining_text)

    if in_span:
        result += "</span>"

    return result


def ansi_lines_to_html(lines: list[str]) -> str:
    """Convert ANSI lines to ``div``-wrapped HTML."""
    return "".join(
        f'<div class="ansi-line">{ansi_to_html(line) or "&nbsp;"}</div>'
        for line in lines
    )

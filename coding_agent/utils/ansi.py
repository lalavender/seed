"""ANSI 转义序列常量与文本处理工具。"""

import os
import re
import sys
from collections.abc import Callable
from typing import TextIO

# 固定 ANSI 控制序列，集中管理，避免散落的 "\x1b..." 字面量。
ESC = "\x1b"
BEL = "\x07"

RESET_ALL = "\x1b[0m"
RESET_FG = "\x1b[39m"
RESET_BG = "\x1b[49m"

BOLD_ON = "\x1b[1m"
BOLD_OFF = "\x1b[22m"

BRACKETED_PASTE_START = "\x1b[200~"
BRACKETED_PASTE_END = "\x1b[201~"

# OSC 8 超链接：\x1b]8;;<url>\x07<text>\x1b]8;;\x07
OSC8_OPEN = "\x1b]8;;"
OSC8_CLOSE = "\x1b]8;;\x07"

# OSC 133 shell 集成区段标记
OSC133_ZONE_START = "\x1b]133;A\x07"
OSC133_ZONE_END = "\x1b]133;B\x07"
OSC133_ZONE_FINAL = "\x1b]133;C\x07"

# OSC 52 剪贴板
OSC52_PREFIX = "\x1b]52;c;"

_ANSI_RE = re.compile(
    r"(?:\x1B\][\s\S]*?(?:\x07|\x1B\\|\x9C))"  # OSC：以 BEL、ST 或 8 位 ST 结束
    r"|[\x1B\x9B][\[\]()#;?]*(?:\d{1,4}(?:[;:]\d{0,4})*)?[\dA-PR-TZcf-nq-uy=><~]"  # CSI
)


def strip_ansi(value: str) -> str:
    """移除字符串中的 OSC 与 CSI 序列。"""
    if "\x1b" not in value and "\x9b" not in value:
        return value
    return _ANSI_RE.sub("", value)


# ============================================================================
# ANSI 样式封装（原 chalk.py）
# ============================================================================

"""轻量 ANSI 样式封装，对应源码中的 ``chalk``。"""

_STYLE_CODES: dict[str, int] = {
    "bold": 1,
    "dim": 2,
    "italic": 3,
    "underline": 4,
    "inverse": 7,
    "strikethrough": 9,
    "black": 30,
    "red": 31,
    "green": 32,
    "yellow": 33,
    "blue": 34,
    "magenta": 35,
    "cyan": 36,
    "white": 37,
    "gray": 90,
    "grey": 90,
}


def _color_enabled(stream: TextIO | None = None) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    force = os.environ.get("FORCE_COLOR", "")
    if force and force != "0":
        return True
    if os.environ.get("TERM") == "dumb":
        return False
    target = stream if stream is not None else sys.stdout
    try:
        return bool(target.isatty())
    except AttributeError, ValueError:
        return False


def _style(code: int) -> Callable[[object], str]:
    def apply(text: object = "") -> str:
        value = str(text)
        if not _color_enabled() or value == "":
            return value
        return f"\x1b[{code}m{value}{RESET_ALL}"

    return apply


class Chalk:
    """用属性访问 ANSI 样式，例如 ``chalk.red("text")``。"""

    bold: Callable[[object], str]
    dim: Callable[[object], str]
    italic: Callable[[object], str]
    underline: Callable[[object], str]
    inverse: Callable[[object], str]
    strikethrough: Callable[[object], str]
    black: Callable[[object], str]
    red: Callable[[object], str]
    green: Callable[[object], str]
    yellow: Callable[[object], str]
    blue: Callable[[object], str]
    magenta: Callable[[object], str]
    cyan: Callable[[object], str]
    white: Callable[[object], str]
    gray: Callable[[object], str]
    grey: Callable[[object], str]

    def __init__(self) -> None:
        for name, code in _STYLE_CODES.items():
            setattr(self, name, _style(code))

    @property
    def level(self) -> int:
        """当前是否启用颜色（1 表示启用）。"""
        return 1 if _color_enabled() else 0

    def rgb(self, r: int, g: int, b: int) -> Callable[[object], str]:
        """返回使用 24 位 RGB 颜色的格式化函数。"""

        def apply(text: object = "") -> str:
            value = str(text)
            if not _color_enabled() or value == "":
                return value
            return f"\x1b[38;2;{r};{g};{b}m{value}{RESET_ALL}"

        return apply

    def hex(self, value: str) -> Callable[[object], str]:
        """返回使用 ``#rrggbb`` 颜色的格式化函数。"""
        normalized = value.lstrip("#")
        r = int(normalized[0:2], 16)
        g = int(normalized[2:4], 16)
        b = int(normalized[4:6], 16)
        return self.rgb(r, g, b)


chalk = Chalk()

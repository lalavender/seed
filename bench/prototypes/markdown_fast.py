"""Phase 2 原型：单段纯文本的增量换行。

只在输入是单行、可打印 ASCII、且不含 Markdown 控制字符时启用。保留已稳定的输出行，
每次追加只重新换行最后一行对应的源文本；其它情况退回现有 Markdown 实现。
"""

from __future__ import annotations

import re

from ui.tui.components.markdown import Markdown
from ui.tui.text.wrap import apply_background_to_line

_PLAIN_ASCII_TOKENS = re.compile(r" +|[^ ]+")
_MARKDOWN_CONTROL = set("\\`*_~[]<>|&.:/@")
_BLOCK_START = re.compile(r"^(?:[#>+\-]|\d{1,9}[.)])")


def is_plain_paragraph(text: str) -> bool:
    """判断是否是可安全走纯文本快路径的单段文本。"""
    if not text or text[:1].isspace() or "\n" in text or "\r" in text or "\t" in text:
        return False
    if not all(char.isprintable() for char in text):
        return False
    if not text.isascii():
        return False
    if any(char in _MARKDOWN_CONTROL for char in text):
        return False
    return _BLOCK_START.match(text) is None


def wrap_ascii_with_offsets(text: str, width: int) -> list[tuple[str, int]]:
    """与 ``_wrap_plain_ascii_line`` 相同，并返回每行在源文本中的起始偏移。"""
    if not text:
        return [("", 0)]
    wrapped: list[tuple[str, int]] = []
    current = ""
    current_width = 0
    current_start = 0

    for match in _PLAIN_ASCII_TOKENS.finditer(text):
        token = match.group(0)
        token_start = match.start()
        token_width = len(token)
        is_whitespace = token[0] == " "

        if token_width > width and not is_whitespace:
            if current:
                wrapped.append((current.rstrip(), current_start))
            for offset in range(0, token_width, width):
                chunk = token[offset : offset + width]
                start = token_start + offset
                if offset + width < token_width:
                    wrapped.append((chunk, start))
                else:
                    current = chunk
                    current_width = len(chunk)
                    current_start = start
            continue

        if current_width + token_width > width and current_width > 0:
            wrapped.append((current.rstrip(), current_start))
            if is_whitespace:
                current = ""
                current_width = 0
                current_start = token_start + token_width
            else:
                current = token
                current_width = token_width
                current_start = token_start
        else:
            if not current:
                current_start = token_start
            current += token
            current_width += token_width

    if current:
        wrapped.append((current, current_start))
    return wrapped or [("", 0)]


class FastMarkdown(Markdown):
    """原型：纯文本段落走增量换行，其它输入退回父类。"""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._plain_text = ""
        self._plain_lines: list[str] = []
        self._plain_line_start = 0
        self._plain_width = -1
        self._plain_padding_x = -1
        self._plain_formatted: list[str] = []
        self._plain_ok = False

    def _reset_plain(self) -> None:
        self._plain_text = ""
        self._plain_lines = []
        self._plain_line_start = 0
        self._plain_width = -1
        self._plain_padding_x = -1
        self._plain_formatted = []
        self._plain_ok = False

    def _format_plain(self, lines: list[str], width: int, padding_x: int) -> list[str]:
        left_margin = " " * padding_x
        right_margin = " " * padding_x
        bg_fn = self.default_text_style.bg_color if self.default_text_style else None
        content_lines: list[str] = []
        for line in lines:
            line_with_margins = left_margin + line + right_margin
            if len(line_with_margins) > width:
                line_with_margins = line_with_margins[:width]
            if bg_fn is not None:
                content_lines.append(
                    apply_background_to_line(line_with_margins, width, bg_fn)
                )
            else:
                content_lines.append(
                    line_with_margins + " " * max(0, width - len(line_with_margins))
                )
        return content_lines

    def render(self, width: int) -> list[str]:
        if (
            self._cachedLines is not None
            and self._cachedText == self.text
            and self._cachedWidth == width
        ):
            return self._cachedLines

        padding_x = max(0, min(self.padding_x, (width - 1) // 2))
        content_width = max(1, width - padding_x * 2)
        if not self.text or (self.text[0].isspace() and self.text.strip() == ""):
            self._reset_plain()
            self._cachedText = self.text
            self._cachedWidth = width
            self._cachedLines = []
            return []

        normalized_text = (
            self.text.replace("\t", "   ") if "\t" in self.text else self.text
        )
        if (
            self._plain_ok
            and normalized_text.startswith(self._plain_text)
            and self._plain_width == content_width
            and self._plain_padding_x == padding_x
        ):
            suffix = normalized_text[len(self._plain_text) :]
            if any(
                not char.isprintable()
                or not char.isascii()
                or char in _MARKDOWN_CONTROL
                for char in suffix
            ):
                self._reset_plain()
        else:
            self._reset_plain()
            self._plain_ok = is_plain_paragraph(normalized_text)
        if not self._plain_ok:
            self._reset_plain()
            return super().render(width)

        if not self._plain_text:
            wrapped = wrap_ascii_with_offsets(normalized_text, content_width)
            self._plain_lines = [line for line, _ in wrapped]
            self._plain_line_start = wrapped[-1][1]
            self._plain_formatted = self._format_plain(
                self._plain_lines, width, padding_x
            )
        else:
            stable = max(0, len(self._plain_lines) - 1)
            tail = normalized_text[self._plain_line_start :]
            wrapped = wrap_ascii_with_offsets(tail, content_width)
            self._plain_lines = [
                *self._plain_lines[:stable],
                *(line for line, _ in wrapped),
            ]
            self._plain_line_start += wrapped[-1][1]
            self._plain_formatted = [
                *self._plain_formatted[:stable],
                *self._format_plain(self._plain_lines[stable:], width, padding_x),
            ]
        self._plain_text = normalized_text
        self._plain_width = content_width
        self._plain_padding_x = padding_x

        content_lines = self._plain_formatted
        empty_line = " " * width
        bg_fn = self.default_text_style.bg_color if self.default_text_style else None
        empty_lines = [
            bg_fn(empty_line) if bg_fn is not None else empty_line
            for _ in range(self.padding_y)
        ]
        result = [*empty_lines, *content_lines, *empty_lines]
        self._cachedText = self.text
        self._cachedWidth = width
        self._cachedLines = result
        return result or [""]

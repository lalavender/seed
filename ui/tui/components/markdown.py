"""Markdown component with padding, wrapping, and background support."""

import re

from ..component import Component
from ..images import is_image_line
from ..markdown.parser import parse_markdown
from ..markdown.renderer import (
    DefaultTextStyle,
    MarkdownOptions,
    MarkdownRenderer,
    MarkdownTheme,
)
from ..text.ansi import AnsiCodeTracker, update_tracker_from_text
from ..text.graphemes import graphemes, is_cjk_break
from ..text.slice import truncate_to_width
from ..text.width import visible_width
from ..text.wrap import (
    apply_background_to_line,
    split_into_tokens_with_ansi,
    wrap_text_with_ansi,
)

# 顶层块的分隔规则：只在完整块之后、下一个顶层块之前的空行切分。
# 列表内部的空行、fence 与缩进代码内部的空行不算；不确定时退回全量解析。
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_INDENTED_FENCE_RE = re.compile(r"^[ \t]+(`{3,}|~{3,})")
_LIST_RE = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])[ \t]+")
_REF_RE = re.compile(r"^ {0,3}\[[^\]]+\]:")
_HTML_RE = re.compile(r"^ {0,3}<")
# 单段纯文本快路径：这些字符会触发 Markdown 内联/块语法，直接退回全量解析。
_MARKDOWN_CONTROL = set("\\`*_~[]<>|&")
# 自动链接会改变纯文本的含义；命中时退回全量解析，避免快路径与解析器不一致。
_AUTOLINK_RE = re.compile(
    r"(?:[A-Za-z][A-Za-z0-9+.-]*://|www\.|\b[^\s@]+@[^\s@]+\.[^\s@]+|\b[\w-]+\.[A-Za-z]{2,}\b)",
    re.IGNORECASE,
)
_BLOCK_START_RE = re.compile(r"^(?:[#>+\-]|\d{1,9}[.)])")
_PLAIN_ASCII_TOKENS = re.compile(r" +|[^ ]+")
_AUTOLINK_LOOKBEHIND_CHARS = 128
_PLAIN_MIN_WIDTH = 10


def _plain_text_is_safe(text: str) -> bool:
    if "\n" in text or "\r" in text or "\t" in text:
        return False
    if not all(char.isprintable() for char in text):
        return False
    if any(char in _MARKDOWN_CONTROL for char in text):
        return False
    return _AUTOLINK_RE.search(text) is None


def _is_plain_paragraph(text: str) -> bool:
    if not text or text[:1].isspace():
        return False
    if not _plain_text_is_safe(text):
        return False
    return _BLOCK_START_RE.match(text) is None


def _autolink_spans_append(prefix: str, suffix: str) -> bool:
    probe = prefix[-_AUTOLINK_LOOKBEHIND_CHARS:] + suffix
    return _AUTOLINK_RE.search(probe) is not None


def _is_plain_suffix_safe(prefix: str, suffix: str) -> bool:
    return _plain_text_is_safe(suffix) and not _autolink_spans_append(prefix, suffix)


def _wrap_ascii_with_offsets(text: str, width: int) -> list[tuple[str, int]]:
    """等价于纯 ASCII 换行，并返回每行在源文本中的起始偏移。"""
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
        wrapped.append((current.rstrip(), current_start))
    return wrapped or [("", 0)]


def _plain_tokens_with_offsets(text: str) -> list[tuple[str, int]]:
    tokens: list[tuple[str, int]] = []
    current = ""
    current_start = 0
    current_kind: str | None = None
    offset = 0
    for segment in graphemes(text):
        start = offset
        offset += len(segment)
        is_space = segment == " "
        if not is_space and is_cjk_break(segment):
            if current:
                tokens.append((current, current_start))
                current = ""
                current_kind = None
            tokens.append((segment, start))
            continue
        kind = "space" if is_space else "word"
        if current and current_kind != kind:
            tokens.append((current, current_start))
            current = ""
        if not current:
            current_start = start
        current += segment
        current_kind = kind
    if current:
        tokens.append((current, current_start))
    return tokens


def _break_plain_token_with_offsets(
    token: str, start: int, width: int
) -> list[tuple[str, int]]:
    pieces: list[tuple[str, int]] = []
    current = ""
    current_width = 0
    current_start = start
    offset = start
    for segment in graphemes(token):
        segment_width = visible_width(segment)
        if current_width + segment_width > width and current_width > 0:
            pieces.append((current, current_start))
            current = ""
            current_width = 0
            current_start = offset
        current += segment
        current_width += segment_width
        offset += len(segment)
    if current:
        pieces.append((current, current_start))
    return pieces or [("", start)]


def _wrap_styled_with_offsets(
    text: str, width: int, initial_prefix: str = "", initial_start: int = 0
) -> list[tuple[str, int, str]] | None:
    """带 ANSI 的换行，返回每行、源偏移与行首活动样式。

    超长单词需要切分 ANSI token；这里直接返回 ``None``，让调用方走全量解析。
    """
    if not text and not initial_prefix:
        return [("", 0, "")]
    tracker = AnsiCodeTracker()
    if initial_prefix:
        update_tracker_from_text(initial_prefix, tracker)
    tokens = split_into_tokens_with_ansi(text)
    wrapped: list[tuple[str, int, str]] = []
    current = initial_prefix
    current_width = 0
    current_start = initial_start
    current_prefix = initial_prefix
    offset = 0
    for token in tokens:
        token_start = initial_start + offset
        offset += len(token)
        token_width = visible_width(token)
        is_whitespace = token.strip() == ""
        if token_width > width and not is_whitespace:
            return None
        if current_width + token_width > width and current_width > 0:
            line = current.rstrip()
            reset = tracker.get_line_end_reset()
            if reset:
                line += reset
            wrapped.append((line, current_start, current_prefix))
            if is_whitespace:
                current = tracker.get_active_codes()
                current_width = 0
                current_start = token_start + len(token)
            else:
                current = tracker.get_active_codes() + token
                current_width = token_width
                current_start = token_start
            current_prefix = tracker.get_active_codes()
        else:
            if not current:
                current_start = token_start
                current_prefix = tracker.get_active_codes()
            current += token
            current_width += token_width
        if "\x1b" in token:
            update_tracker_from_text(token, tracker)
    if current:
        wrapped.append((current, current_start, current_prefix))
    return [(line.rstrip(), start, prefix) for line, start, prefix in wrapped]


def _wrap_plain_with_offsets(text: str, width: int) -> list[tuple[str, int]]:
    if not text:
        return [("", 0)]
    if text.isascii():
        if len(text) <= width:
            return [(text.rstrip(), 0)]
        return _wrap_ascii_with_offsets(text, width)
    if visible_width(text) <= width:
        return [(text.rstrip(), 0)]
    tokens = _plain_tokens_with_offsets(text)
    wrapped: list[tuple[str, int]] = []
    current = ""
    current_width = 0
    current_start = 0
    for token, token_start in tokens:
        token_width = visible_width(token)
        is_whitespace = token.strip() == ""
        if token_width > width and not is_whitespace:
            if current:
                wrapped.append((current.rstrip(), current_start))
            broken = _break_plain_token_with_offsets(token, token_start, width)
            wrapped.extend(broken[:-1])
            current, current_start = broken[-1]
            current_width = visible_width(current)
            continue
        if current_width + token_width > width and current_width > 0:
            wrapped.append((current.rstrip(), current_start))
            if is_whitespace:
                current = ""
                current_width = 0
                current_start = token_start + len(token)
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
        wrapped.append((current.rstrip(), current_start))
    return wrapped or [("", 0)]


def _line_is_incremental_unsafe(line: str) -> bool:
    return bool(
        _REF_RE.match(line) or _HTML_RE.match(line) or _INDENTED_FENCE_RE.match(line)
    )


class _IncrementalScanner:
    def __init__(self) -> None:
        self.text = ""
        self.scanned = 0
        self.boundary = 0
        self.safe = True
        self.fence: tuple[str, int] | None = None
        self.previous = ""
        self.blank_start = -1

    def reset(self) -> None:
        self.__init__()

    def scan(self, text: str) -> tuple[int, bool]:
        if not text.startswith(self.text):
            self.reset()
        self.text = text
        new_text = text[self.scanned :]
        last_newline = max(new_text.rfind("\n"), new_text.rfind("\r"))
        if last_newline < 0:
            segment = ""
            end = self.scanned
        else:
            segment = new_text[: last_newline + 1]
            end = self.scanned + len(segment)
        offset = self.scanned
        for line in segment.splitlines(keepends=True):
            self._scan_line(line, offset)
            offset += len(line)
        self.scanned = end
        partial = text[end:]
        if partial and _line_is_incremental_unsafe(partial):
            self.safe = False
        return self.boundary, self.safe

    def _scan_line(self, line: str, offset: int) -> None:
        body = line.rstrip("\r\n")
        stripped = body.strip()
        if _line_is_incremental_unsafe(body):
            self.safe = False
        if self.fence is not None:
            match = _FENCE_RE.match(body)
            if match is not None:
                marker = match.group(1)
                if (
                    marker[0] == self.fence[0]
                    and len(marker) >= self.fence[1]
                    and not body[match.end() :].strip()
                ):
                    self.fence = None
            if stripped:
                self.previous = body
            return
        match = _FENCE_RE.match(body)
        if match is not None:
            marker = match.group(1)
            self.fence = (marker[0], len(marker))
            self.previous = body
            self.blank_start = -1
            return
        if not stripped:
            if self.blank_start < 0:
                self.blank_start = offset
            return
        if self.blank_start >= 0:
            safe = (
                bool(self.previous)
                and not self.previous[:1].isspace()
                and not _LIST_RE.match(self.previous)
                and not _LIST_RE.match(body)
                and not body.lstrip().startswith(">")
                and not body[:1].isspace()
            )
            if safe:
                self.boundary = offset
            self.blank_start = -1
        self.previous = body


class Markdown(Component):
    """Render markdown to terminal lines with padding, wrapping and background."""

    def __init__(
        self,
        text: str,
        padding_x: int,
        padding_y: int,
        theme: MarkdownTheme,
        default_text_style: DefaultTextStyle | None = None,
        options: MarkdownOptions | None = None,
    ) -> None:
        """Create a markdown component with theme and layout options."""
        self.text = text
        self.padding_x = padding_x
        self.padding_y = padding_y
        self.theme = theme
        self.default_text_style = default_text_style
        self.options = options if options is not None else MarkdownOptions()
        self._renderer = MarkdownRenderer(theme, default_text_style, self.options)
        self._cachedText: str | None = None
        self._cachedWidth: int | None = None
        self._cachedLines: list[str] | None = None
        self._inc_source = ""
        self._inc_lines: list[str] = []
        self._inc_width = -1
        self._inc_padding_x = -1
        self._inc_scanner = _IncrementalScanner()
        self._plain_text = ""
        self._plain_source = ""
        self._plain_lines: list[str] = []
        self._plain_starts: list[int] = []
        self._plain_prefixes: list[str] = []
        self._plain_width = -1
        self._plain_padding_x = -1
        self._plain_formatted: list[str] = []
        self._plain_ok = False

    def set_text(self, text: str) -> None:
        self.text = text
        self._cachedText = None
        self._cachedWidth = None
        self._cachedLines = None

    def invalidate(self) -> None:
        self._cachedText = None
        self._cachedWidth = None
        self._cachedLines = None
        self._reset_incremental()
        self._reset_plain()

    def _reset_incremental(self) -> None:
        self._inc_source = ""
        self._inc_lines = []
        self._inc_width = -1
        self._inc_padding_x = -1
        self._inc_scanner.reset()

    def _plain_affixes(self) -> tuple[str, str] | None:
        """返回默认文字样式的 ANSI 前后缀；样式不是简单包裹时返回 None。"""
        styled = self._renderer.apply_default_style("\x00")
        prefix, separator, suffix = styled.partition("\x00")
        return (prefix, suffix) if separator else None

    def _plain_fast_path_supports_style(self) -> bool:
        """默认样式能拆成稳定前后缀时才走快路径。"""
        return self._plain_affixes() is not None

    def _reset_plain(self) -> None:
        self._plain_text = ""
        self._plain_source = ""
        self._plain_lines = []
        self._plain_starts = []
        self._plain_prefixes = []
        self._plain_width = -1
        self._plain_padding_x = -1
        self._plain_formatted = []
        self._plain_ok = False

    def _render_content(
        self, text: str, width: int, padding_x: int, content_width: int
    ) -> list[str]:
        """Parse and format one block segment into terminal lines."""
        tokens = parse_markdown(
            text,
            preserve_markers=self.options.preserve_ordered_list_markers,
        )
        rendered_lines = self._renderer.render_tokens(tokens, content_width)
        wrapped_lines: list[str] = []
        for line in rendered_lines:
            if is_image_line(line):
                wrapped_lines.append(line)
            else:
                wrapped_lines.extend(wrap_text_with_ansi(line, content_width))
        return self._format_content_lines(wrapped_lines, width, padding_x)

    def _format_content_lines(
        self, wrapped_lines: list[str], width: int, padding_x: int
    ) -> list[str]:
        """给已换行的内容加左右边距、截断并补齐背景。"""
        left_margin = " " * padding_x
        right_margin = " " * padding_x
        bg_fn = self.default_text_style.bg_color if self.default_text_style else None
        content_lines: list[str] = []
        for line in wrapped_lines:
            if is_image_line(line):
                content_lines.append(line)
                continue
            line_with_margins = left_margin + line + right_margin
            if visible_width(line_with_margins) > width:
                line_with_margins = truncate_to_width(line_with_margins, width)
            if bg_fn is not None:
                content_lines.append(
                    apply_background_to_line(line_with_margins, width, bg_fn)
                )
            else:
                visible_len = visible_width(line_with_margins)
                content_lines.append(
                    line_with_margins + " " * max(0, width - visible_len)
                )
        return content_lines

    def _render_plain(
        self, text: str, width: int, padding_x: int, content_width: int
    ) -> list[str] | None:
        """单段纯文本只重排最后一行，稳定行直接复用。"""
        affixes = self._plain_affixes()
        if affixes is None:
            return None
        prefix, suffix = affixes
        styled = bool(prefix or suffix)
        source_text = text.rstrip(" ")
        source = prefix + source_text + suffix
        if not self._plain_text:
            if styled:
                wrapped = _wrap_styled_with_offsets(source, content_width)
            else:
                wrapped = [
                    (line, start, "")
                    for line, start in _wrap_plain_with_offsets(
                        source_text, content_width
                    )
                ]
            if wrapped is None:
                return None
            self._plain_lines = [line for line, _, _ in wrapped]
            self._plain_starts = [start for _, start, _ in wrapped]
            self._plain_prefixes = [line_prefix for _, _, line_prefix in wrapped]
            self._plain_formatted = self._format_content_lines(
                self._plain_lines, width, padding_x
            )
        else:
            insertion = len(prefix) + len(self._plain_source)
            index = len(self._plain_starts) - 1
            if styled:
                while (
                    index > 0
                    and source[
                        self._plain_starts[index] : self._plain_starts[index] + 1
                    ].isspace()
                ):
                    index -= 1
            tail_start = self._plain_starts[index]
            if tail_start > insertion:
                return None
            tail = source[tail_start:]
            if styled:
                wrapped = _wrap_styled_with_offsets(
                    tail,
                    content_width,
                    initial_prefix=self._plain_prefixes[index],
                    initial_start=tail_start,
                )
            else:
                wrapped = [
                    (line, start, "")
                    for line, start in _wrap_plain_with_offsets(tail, content_width)
                ]
                wrapped = [
                    (line, tail_start + start, line_prefix)
                    for line, start, line_prefix in wrapped
                ]
            if wrapped is None:
                return None
            self._plain_lines = [
                *self._plain_lines[:index],
                *(line for line, _, _ in wrapped),
            ]
            self._plain_starts = [
                *self._plain_starts[:index],
                *(start for _, start, _ in wrapped),
            ]
            self._plain_prefixes = [
                *self._plain_prefixes[:index],
                *(line_prefix for _, _, line_prefix in wrapped),
            ]
            self._plain_formatted = [
                *self._plain_formatted[:index],
                *self._format_content_lines(
                    self._plain_lines[index:], width, padding_x
                ),
            ]
        self._plain_text = text
        self._plain_source = source_text
        self._plain_width = content_width
        self._plain_padding_x = padding_x
        return self._plain_formatted

    def render(self, width: int) -> list[str]:
        if (
            self._cachedLines is not None
            and self._cachedText == self.text
            and self._cachedWidth == width
        ):
            return self._cachedLines

        padding_x = max(0, min(self.padding_x, (width - 1) // 2))
        content_width = max(1, width - padding_x * 2)

        if not self.text or (self.text[0].isspace() and not self.text.strip()):
            self._reset_incremental()
            self._cachedText = self.text
            self._cachedWidth = width
            self._cachedLines = []
            return []

        normalized_text = (
            self.text.replace("\t", "   ") if "\t" in self.text else self.text
        )
        plain_ok = (
            content_width >= _PLAIN_MIN_WIDTH
            and self._plain_fast_path_supports_style()
            and self._plain_ok
            and normalized_text.startswith(self._plain_text)
            and self._plain_width == content_width
            and self._plain_padding_x == padding_x
        )
        if plain_ok:
            suffix = normalized_text[len(self._plain_text) :]
            plain_ok = _is_plain_suffix_safe(self._plain_text, suffix)
        else:
            self._reset_plain()
            plain_ok = (
                content_width >= _PLAIN_MIN_WIDTH
                and self._plain_fast_path_supports_style()
                and _is_plain_paragraph(normalized_text)
            )
        content_lines: list[str] | None = None
        if plain_ok:
            self._plain_ok = True
            content_lines = self._render_plain(
                normalized_text, width, padding_x, content_width
            )
            if content_lines is None:
                self._reset_plain()
        if content_lines is None:
            self._reset_plain()
            if not normalized_text.startswith(self._inc_scanner.text):
                self._reset_incremental()
            boundary, incremental = self._inc_scanner.scan(normalized_text)
            if (
                self._inc_width != width
                or self._inc_padding_x != padding_x
                or not incremental
            ):
                self._reset_incremental()
            if not normalized_text.startswith(self._inc_source):
                self._reset_incremental()
            self._inc_width = width
            self._inc_padding_x = padding_x
            if incremental:
                if boundary > len(self._inc_source):
                    segment = normalized_text[len(self._inc_source) : boundary]
                    self._inc_lines.extend(
                        self._render_content(segment, width, padding_x, content_width)
                    )
                    self._inc_source = normalized_text[:boundary]
                tail = normalized_text[len(self._inc_source) :]
                content_lines = [
                    *self._inc_lines,
                    *(
                        self._render_content(tail, width, padding_x, content_width)
                        if tail
                        else []
                    ),
                ]
            else:
                content_lines = self._render_content(
                    normalized_text, width, padding_x, content_width
                )

        empty_line = " " * width
        bg_fn = self.default_text_style.bg_color if self.default_text_style else None
        empty_lines = [
            apply_background_to_line(empty_line, width, bg_fn)
            if bg_fn is not None
            else empty_line
            for _ in range(self.padding_y)
        ]

        result = [*empty_lines, *content_lines, *empty_lines]
        self._cachedText = self.text
        self._cachedWidth = width
        self._cachedLines = result
        return result or [""]

"""Token renderer for markdown.

The renderer turns Seed-style tokens (see ``tokens.py``) into styled terminal
lines. Margins, background colors and the outer wrapping pass live in
``ui/tui/components/markdown.py``.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

from ..images import get_capabilities, hyperlink
from ..text.width import visible_width
from ..text.wrap import wrap_text_with_ansi
from .tokens import Token

StyleFn = Callable[[str], str]
HighlightFn = Callable[[str, str | None], list[str]]
Sentinel = "\u0000"

_STYLE_RESET_RE = re.compile("\x1b\\[0m")


@dataclass(frozen=True, slots=True)
class DefaultTextStyle:
    """Default text styling applied to markdown content."""

    color: StyleFn | None = None
    bg_color: StyleFn | None = None
    bold: bool = False
    italic: bool = False
    strikethrough: bool = False
    underline: bool = False


@dataclass(frozen=True, slots=True)
class MarkdownOptions:
    """Options for the markdown renderer."""

    preserve_ordered_list_markers: bool = False


@dataclass(frozen=True, slots=True)
class MarkdownTheme:
    """Theme functions for markdown elements.

    Each function takes text and returns styled text with ANSI codes; colors are
    the caller's choice, only the layout is fixed by the renderer.
    """

    heading: StyleFn
    link: StyleFn
    link_url: StyleFn
    code: StyleFn
    code_block: StyleFn
    code_block_border: StyleFn
    quote: StyleFn
    quote_border: StyleFn
    hr: StyleFn
    list_bullet: StyleFn
    bold: StyleFn
    italic: StyleFn
    strikethrough: StyleFn
    underline: StyleFn
    highlight_code: HighlightFn | None = None
    code_block_indent: str = "  "


@dataclass(slots=True)
class InlineStyleContext:
    """How inline tokens restore the surrounding style after their own reset."""

    apply_text: StyleFn
    style_prefix: str


def _images_hyperlinks_enabled() -> bool:
    """Return whether the terminal can display OSC 8 hyperlinks."""
    return bool(get_capabilities().hyperlinks)


def _hyperlink(text: str, url: str) -> str:
    """Wrap text in an OSC 8 hyperlink."""
    return hyperlink(text, url)


class MarkdownRenderer:
    """Render Seed-style tokens to styled, unwrapped-by-the-component lines."""

    def __init__(
        self,
        theme: MarkdownTheme,
        default_text_style: DefaultTextStyle | None = None,
        options: MarkdownOptions | None = None,
    ) -> None:
        """Create a renderer with the given theme and default text style."""
        self.theme = theme
        self.default_text_style = default_text_style
        self.options = options if options is not None else MarkdownOptions()
        self._defaultStylePrefix: str | None = None

    def render_tokens(self, tokens: list[Token], width: int) -> list[str]:
        """Render every top-level token, matching the upstream block loop."""
        lines: list[str] = []
        for index, token in enumerate(tokens):
            next_type = tokens[index + 1].type if index + 1 < len(tokens) else None
            lines.extend(self.render_token(token, width, next_type))
        return lines

    def render_token(
        self,
        token: Token,
        width: int,
        next_token_type: str | None = None,
        style_context: InlineStyleContext | None = None,
    ) -> list[str]:
        """Render one block token."""
        lines: list[str] = []

        if token.type == "heading":
            heading_style = self._heading_style(token.depth)
            heading_context = InlineStyleContext(
                apply_text=heading_style,
                style_prefix=self.get_style_prefix(heading_style),
            )
            heading_text = self.render_inline_tokens(token.tokens, heading_context)
            prefix = "#" * token.depth + " "
            styled_heading = (
                heading_style(prefix) + heading_text
                if token.depth >= 3
                else heading_text
            )
            lines.append(styled_heading)
            if next_token_type is not None and next_token_type != "space":
                lines.append("")

        elif token.type == "paragraph":
            lines.append(self.render_inline_tokens(token.tokens, style_context))
            if (
                next_token_type is not None
                and next_token_type != "list"
                and next_token_type != "space"
            ):
                lines.append("")

        elif token.type == "text":
            lines.append(self.render_inline_tokens([token], style_context))

        elif token.type == "code":
            lines.extend(self._render_code(token, next_token_type))

        elif token.type == "list":
            lines.extend(self.render_list(token, 0, width, style_context))

        elif token.type == "table":
            lines.extend(
                self.render_table(token, width, next_token_type, style_context)
            )

        elif token.type == "blockquote":
            lines.extend(self._render_blockquote(token, width, next_token_type))

        elif token.type == "hr":
            lines.append(self.theme.hr("─" * min(width, 80)))
            if next_token_type is not None and next_token_type != "space":
                lines.append("")

        elif token.type == "html":
            lines.append(self.apply_default_style(token.text.strip()))

        elif token.type == "space":
            lines.append("")

        elif token.text:
            lines.append(token.text)

        return lines

    def _heading_style(self, level: int) -> StyleFn:
        if level == 1:
            return lambda text: self.theme.heading(
                self.theme.bold(self.theme.underline(text))
            )
        return lambda text: self.theme.heading(self.theme.bold(text))

    def _render_code(self, token: Token, next_token_type: str | None) -> list[str]:
        lines: list[str] = []
        indent = self.theme.code_block_indent
        lines.append(self.theme.code_block_border(f"```{token.lang or ''}"))
        if self.theme.highlight_code is not None:
            lines.extend(
                f"{indent}{highlighted}"
                for highlighted in self.theme.highlight_code(token.text, token.lang)
            )
        else:
            lines.extend(
                f"{indent}{self.theme.code_block(code_line)}"
                for code_line in token.text.split("\n")
            )
        lines.append(self.theme.code_block_border("```"))
        if next_token_type is not None and next_token_type != "space":
            lines.append("")
        return lines

    def _render_blockquote(
        self, token: Token, width: int, next_token_type: str | None
    ) -> list[str]:
        lines: list[str] = []

        def quote_style(text: str) -> str:
            return self.theme.quote(self.theme.italic(text))

        quote_prefix = self.get_style_prefix(quote_style)

        def apply_quote_style(line: str) -> str:
            if not quote_prefix:
                return quote_style(line)
            with_reapplied = _STYLE_RESET_RE.sub(
                lambda match: f"{match.group(0)}{quote_prefix}", line
            )
            return quote_style(with_reapplied)

        content_width = max(1, width - 2)
        inline_context = InlineStyleContext(
            apply_text=lambda text: text,
            style_prefix=quote_prefix,
        )

        rendered: list[str] = []
        for index, child in enumerate(token.tokens):
            next_child = (
                token.tokens[index + 1] if index + 1 < len(token.tokens) else None
            )
            rendered.extend(
                self.render_token(
                    child,
                    content_width,
                    next_child.type if next_child is not None else None,
                    inline_context,
                )
            )

        while rendered and rendered[-1] == "":
            rendered.pop()

        lines.extend(
            self.theme.quote_border("│ ") + wrapped
            for quote_line in rendered
            for wrapped in wrap_text_with_ansi(
                apply_quote_style(quote_line), content_width
            )
        )

        if next_token_type is not None and next_token_type != "space":
            lines.append("")
        return lines

    def render_inline_tokens(
        self,
        tokens: list[Token],
        style_context: InlineStyleContext | None = None,
    ) -> str:
        """Render inline tokens to a single styled string."""
        context = style_context or self.default_inline_style_context()
        apply_text = context.apply_text
        style_prefix = context.style_prefix

        def with_newlines(text: str) -> str:
            return "\n".join(apply_text(segment) for segment in text.split("\n"))

        result = ""
        for token in tokens:
            if token.type == "text":
                if token.tokens:
                    result += self.render_inline_tokens(token.tokens, context)
                else:
                    result += with_newlines(token.text)

            elif token.type == "paragraph":
                result += self.render_inline_tokens(token.tokens, context)

            elif token.type == "strong":
                content = self.render_inline_tokens(token.tokens, context)
                result += self.theme.bold(content) + style_prefix

            elif token.type == "em":
                content = self.render_inline_tokens(token.tokens, context)
                result += self.theme.italic(content) + style_prefix

            elif token.type == "codespan":
                result += self.theme.code(token.text) + style_prefix

            elif token.type == "link":
                result += self._render_link(token, context) + style_prefix

            elif token.type == "br":
                result += "\n"

            elif token.type == "del":
                content = self.render_inline_tokens(token.tokens, context)
                result += self.theme.strikethrough(content) + style_prefix

            elif token.type in ("html", "image") or token.text:
                result += with_newlines(token.text)

        while style_prefix and result.endswith(style_prefix):
            result = result[: -len(style_prefix)]

        return result

    def _render_link(self, token: Token, context: InlineStyleContext) -> str:
        link_text = self.render_inline_tokens(token.tokens, context)
        styled_link = self.theme.link(self.theme.underline(link_text))

        if _images_hyperlinks_enabled():
            # OSC 8: the URL is not printed inline, only the link text.
            return _hyperlink(styled_link, token.href or "")

        href = token.href or ""
        href_for_comparison = href.removeprefix("mailto:")
        if token.text == href or token.text == href_for_comparison:
            return styled_link
        return styled_link + self.theme.link_url(f" ({href})")

    def render_list(
        self,
        token: Token,
        depth: int,
        width: int,
        style_context: InlineStyleContext | None = None,
    ) -> list[str]:
        """Render a (possibly nested) list."""
        lines: list[str] = []
        indent = "    " * depth
        start_number = token.start if token.ordered else 1
        preserve = self.options.preserve_ordered_list_markers

        for index, item in enumerate(token.items):
            is_last_item = index == len(token.items) - 1
            if token.ordered:
                bullet = (
                    item.marker if preserve else None
                ) or f"{start_number + index}. "
            else:
                bullet = (item.marker if preserve else None) or "- "
            task_marker = f"[{'x' if item.checked else ' '}] " if item.task else ""
            marker = f"{bullet}{task_marker}"
            first_prefix = indent + self.theme.list_bullet(marker)
            continuation_prefix = indent + " " * visible_width(marker)
            item_width = max(1, width - visible_width(first_prefix))
            rendered_any_line = False

            for item_token in item.tokens:
                if item_token.type == "list":
                    lines.extend(
                        self.render_list(item_token, depth + 1, width, style_context)
                    )
                    rendered_any_line = True
                    continue

                for line in self.render_token(
                    item_token, item_width, None, style_context
                ):
                    for wrapped_line in wrap_text_with_ansi(line, item_width):
                        prefix = (
                            continuation_prefix if rendered_any_line else first_prefix
                        )
                        lines.append(prefix + wrapped_line)
                        rendered_any_line = True

            if not rendered_any_line:
                lines.append(first_prefix)

            if token.loose and not is_last_item:
                lines.append("")

        return lines

    def get_longest_word_width(self, text: str, max_width: int | None = None) -> int:
        """Return the visible width of the longest word in ``text``."""
        longest = 0
        for word in text.split():
            longest = max(longest, visible_width(word))
        if max_width is None:
            return longest
        return min(longest, max_width)

    def wrap_cell_text(self, text: str, max_width: int) -> list[str]:
        return wrap_text_with_ansi(text, max(1, max_width))

    def render_table(
        self,
        token: Token,
        available_width: int,
        next_token_type: str | None = None,
        style_context: InlineStyleContext | None = None,
    ) -> list[str]:
        """Render a table with width-aware cell wrapping."""
        lines: list[str] = []
        num_cols = len(token.header)
        if num_cols == 0:
            return lines

        border_overhead = 3 * num_cols + 1
        available_for_cells = available_width - border_overhead
        if available_for_cells < num_cols:
            fallback = (
                wrap_text_with_ansi(token.raw, available_width) if token.raw else []
            )
            if next_token_type is not None and next_token_type != "space":
                fallback.append("")
            return fallback

        max_unbroken_word_width = 30

        natural_widths: list[int] = []
        min_word_widths: list[int] = []
        for index in range(num_cols):
            header_text = self.render_inline_tokens(token.header[index], style_context)
            natural_widths.append(visible_width(header_text))
            min_word_widths.append(
                max(
                    1, self.get_longest_word_width(header_text, max_unbroken_word_width)
                )
            )

        for row in token.rows:
            for index, cell in enumerate(row):
                cell_text = self.render_inline_tokens(cell, style_context)
                natural_widths[index] = max(
                    natural_widths[index], visible_width(cell_text)
                )
                min_word_widths[index] = max(
                    min_word_widths[index],
                    self.get_longest_word_width(cell_text, max_unbroken_word_width),
                )

        min_column_widths = list(min_word_widths)
        min_cells_width = sum(min_column_widths)

        if min_cells_width > available_for_cells:
            min_column_widths = [1] * num_cols
            remaining = available_for_cells - num_cols
            if remaining > 0:
                total_weight = sum(max(0, width - 1) for width in min_word_widths)
                growth = [
                    (
                        int((max(0, width - 1) / total_weight) * remaining)
                        if total_weight > 0
                        else 0
                    )
                    for width in min_word_widths
                ]
                for index in range(num_cols):
                    min_column_widths[index] += growth[index]

                allocated = sum(growth)
                leftover = remaining - allocated
                index = 0
                while leftover > 0 and index < num_cols:
                    min_column_widths[index] += 1
                    leftover -= 1
                    index += 1

            min_cells_width = sum(min_column_widths)

        total_natural_width = sum(natural_widths) + border_overhead
        if total_natural_width <= available_width:
            column_widths = [
                max(natural_widths[index], min_column_widths[index])
                for index in range(num_cols)
            ]
        else:
            total_grow_potential = sum(
                max(0, natural_widths[index] - min_column_widths[index])
                for index in range(num_cols)
            )
            extra_width = max(0, available_for_cells - min_cells_width)
            column_widths = []
            for index in range(num_cols):
                natural = natural_widths[index]
                min_width = min_column_widths[index]
                grow = 0
                if total_grow_potential > 0:
                    grow = int(
                        (max(0, natural - min_width) / total_grow_potential)
                        * extra_width
                    )
                column_widths.append(min_width + grow)

            allocated = sum(column_widths)
            remaining = available_for_cells - allocated
            while remaining > 0:
                grew = False
                for index in range(num_cols):
                    if remaining <= 0:
                        break
                    if column_widths[index] < natural_widths[index]:
                        column_widths[index] += 1
                        remaining -= 1
                        grew = True
                if not grew:
                    break

        top_border_cells = ["─" * width for width in column_widths]
        lines.append(f"┌─{'─┬─'.join(top_border_cells)}─┐")

        header_cell_lines = [
            self.wrap_cell_text(
                self.render_inline_tokens(cell, style_context), column_widths[index]
            )
            for index, cell in enumerate(token.header)
        ]
        header_line_count = max(len(cell) for cell in header_cell_lines)
        for line_index in range(header_line_count):
            row_parts = []
            for col_index, cell_lines in enumerate(header_cell_lines):
                text = cell_lines[line_index] if line_index < len(cell_lines) else ""
                padded = text + " " * max(
                    0, column_widths[col_index] - visible_width(text)
                )
                row_parts.append(self.theme.bold(padded))
            lines.append(f"│ {' │ '.join(row_parts)} │")

        separator_cells = ["─" * width for width in column_widths]
        separator_line = f"├─{'─┼─'.join(separator_cells)}─┤"
        lines.append(separator_line)

        for row_index, row in enumerate(token.rows):
            row_cell_lines = [
                self.wrap_cell_text(
                    self.render_inline_tokens(cell, style_context), column_widths[index]
                )
                for index, cell in enumerate(row)
            ]
            row_line_count = max(len(cell) for cell in row_cell_lines)
            for line_index in range(row_line_count):
                row_parts = []
                for col_index, cell_lines in enumerate(row_cell_lines):
                    text = (
                        cell_lines[line_index] if line_index < len(cell_lines) else ""
                    )
                    row_parts.append(
                        text
                        + " " * max(0, column_widths[col_index] - visible_width(text))
                    )
                lines.append(f"│ {' │ '.join(row_parts)} │")

            if row_index < len(token.rows) - 1:
                lines.append(separator_line)

        bottom_border_cells = ["─" * width for width in column_widths]
        lines.append(f"└─{'─┴─'.join(bottom_border_cells)}─┘")

        if next_token_type is not None and next_token_type != "space":
            lines.append("")
        return lines

    def apply_default_style(self, text: str) -> str:
        """Apply the default text style; background is applied by the component."""
        if self.default_text_style is None:
            return text

        styled = text
        style = self.default_text_style
        if style.color is not None:
            styled = style.color(styled)
        if style.bold:
            styled = self.theme.bold(styled)
        if style.italic:
            styled = self.theme.italic(styled)
        if style.strikethrough:
            styled = self.theme.strikethrough(styled)
        if style.underline:
            styled = self.theme.underline(styled)
        return styled

    def get_default_style_prefix(self) -> str:
        if self.default_text_style is None:
            return ""
        if self._defaultStylePrefix is not None:
            return self._defaultStylePrefix
        self._defaultStylePrefix = self._style_prefix(self.apply_default_style)
        return self._defaultStylePrefix

    def default_inline_style_context(self) -> InlineStyleContext:
        return InlineStyleContext(
            apply_text=self.apply_default_style,
            style_prefix=self.get_default_style_prefix(),
        )

    def get_style_prefix(self, style_fn: StyleFn) -> str:
        return self._style_prefix(style_fn)

    @staticmethod
    def _style_prefix(style_fn: StyleFn) -> str:
        styled = style_fn(Sentinel)
        sentinel_index = styled.find(Sentinel)
        return styled[:sentinel_index] if sentinel_index >= 0 else ""

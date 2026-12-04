"""Markdown component with padding, wrapping, and background support."""

from ..component import Component
from ..images import is_image_line
from ..markdown.parser import parse_markdown
from ..markdown.renderer import (
    DefaultTextStyle,
    MarkdownOptions,
    MarkdownRenderer,
    MarkdownTheme,
)
from ..text.slice import truncate_to_width
from ..text.width import visible_width
from ..text.wrap import apply_background_to_line, wrap_text_with_ansi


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

    def set_text(self, text: str) -> None:
        self.text = text
        self.invalidate()

    def invalidate(self) -> None:
        self._cachedText = None
        self._cachedWidth = None
        self._cachedLines = None

    def render(self, width: int) -> list[str]:
        if (
            self._cachedLines is not None
            and self._cachedText == self.text
            and self._cachedWidth == width
        ):
            return self._cachedLines

        padding_x = max(0, min(self.padding_x, (width - 1) // 2))
        content_width = max(1, width - padding_x * 2)

        if not self.text or self.text.strip() == "":
            self._cachedText = self.text
            self._cachedWidth = width
            self._cachedLines = []
            return []

        normalized_text = self.text.replace("\t", "   ")
        tokens = parse_markdown(
            normalized_text,
            preserve_markers=self.options.preserve_ordered_list_markers,
        )
        rendered_lines = self._renderer.render_tokens(tokens, content_width)

        wrapped_lines: list[str] = []
        for line in rendered_lines:
            if is_image_line(line):
                wrapped_lines.append(line)
            else:
                wrapped_lines.extend(wrap_text_with_ansi(line, content_width))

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

        empty_line = " " * width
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

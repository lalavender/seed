"""Wrapped text component with padding and optional background."""

from collections.abc import Callable

from ..component import Component
from ..text.width import visible_width
from ..text.wrap import apply_background_to_line, wrap_text_with_ansi


class Text(Component):
    """Multi-line text with word wrapping, padding and optional background."""

    def __init__(
        self,
        text: str = "",
        padding_x: int = 1,
        padding_y: int = 1,
        custom_bg_fn: Callable[[str], str] | None = None,
    ) -> None:
        """Create a text component with the given padding and background."""
        self.text = text
        self.padding_x = padding_x
        self.padding_y = padding_y
        self.custom_bg_fn = custom_bg_fn
        self._cachedText: str | None = None
        self._cachedWidth: int | None = None
        self._cachedLines: list[str] | None = None

    def set_text(self, text: str) -> None:
        self.text = text
        self.invalidate()

    def set_custom_bg_fn(self, custom_bg_fn: Callable[[str], str] | None) -> None:
        self.custom_bg_fn = custom_bg_fn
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

        if not self.text or self.text.strip() == "":
            self._cachedText = self.text
            self._cachedWidth = width
            self._cachedLines = []
            return []

        normalized_text = self.text.replace("\t", "   ")
        content_width = max(1, width - self.padding_x * 2)
        wrapped_lines = wrap_text_with_ansi(normalized_text, content_width)

        left_margin = " " * self.padding_x
        content_lines: list[str] = []
        for line in wrapped_lines:
            line_with_margins = left_margin + line + left_margin
            if self.custom_bg_fn is not None:
                content_lines.append(
                    apply_background_to_line(
                        line_with_margins, width, self.custom_bg_fn
                    )
                )
            else:
                visible_len = visible_width(line_with_margins)
                content_lines.append(
                    line_with_margins + " " * max(0, width - visible_len)
                )

        empty_line = " " * width
        empty_lines = [
            apply_background_to_line(empty_line, width, self.custom_bg_fn)
            if self.custom_bg_fn is not None
            else empty_line
            for _ in range(self.padding_y)
        ]

        result = [*empty_lines, *content_lines, *empty_lines]
        self._cachedText = self.text
        self._cachedWidth = width
        self._cachedLines = result
        return result or [""]

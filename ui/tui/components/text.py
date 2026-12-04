"""Wrapped text component with padding and optional background."""

from collections.abc import Callable

from ..component import Component
from ..text.ansi import AnsiCodeTracker, update_tracker_from_text
from ..text.slice import truncate_to_width
from ..text.width import visible_width
from ..text.wrap import (
    apply_background_to_line,
    wrap_single_line,
)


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
        self._text_state: list[str] = [text]
        self.padding_x = padding_x
        self.padding_y = padding_y
        self.custom_bg_fn = custom_bg_fn
        self._cachedText: str | None = None
        self._cachedWidth: int | None = None
        self._cachedLines: list[str] | None = None
        self._wrap_prefix = ""
        self._wrap_lines: list[str] = []
        self._wrap_tracker: AnsiCodeTracker | None = None
        self._wrap_width = -1
        self._wrap_padding_x = -1

    @property
    def text(self) -> str:
        """Current text content."""
        return self._text_state[0]

    def set_text(self, text: str) -> None:
        self._text_state[0] = text
        self._cachedText = None
        self._cachedWidth = None
        self._cachedLines = None

    def set_custom_bg_fn(self, custom_bg_fn: Callable[[str], str] | None) -> None:
        self.custom_bg_fn = custom_bg_fn
        self.invalidate()

    def invalidate(self) -> None:
        self._cachedText = None
        self._cachedWidth = None
        self._cachedLines = None
        self._reset_wrap_cache()

    def _reset_wrap_cache(self) -> None:
        self._wrap_prefix = ""
        self._wrap_lines = []
        self._wrap_tracker = None
        self._wrap_width = -1
        self._wrap_padding_x = -1

    def _format_content_line(self, line: str, width: int, padding_x: int) -> str:
        left_margin = " " * padding_x
        line_with_margins = left_margin + line + left_margin
        visible_len = visible_width(line_with_margins)
        if visible_len > width:
            # A grapheme wider than the viewport cannot be wrapped further.
            line_with_margins = truncate_to_width(line_with_margins, width)
            visible_len = visible_width(line_with_margins)
        if self.custom_bg_fn is not None:
            return apply_background_to_line(line_with_margins, width, self.custom_bg_fn)
        return line_with_margins + " " * max(0, width - visible_len)

    def _wrap_appended_text(
        self, text: str, width: int, content_width: int
    ) -> list[str]:
        """Wrap only the suffix after the last cached newline."""
        padding_x = max(0, min(self.padding_x, (width - 1) // 2))
        cache_valid = (
            self._wrap_tracker is not None
            and self._wrap_width == width
            and self._wrap_padding_x == padding_x
            and text.startswith(self._wrap_prefix)
        )
        if not cache_valid:
            self._reset_wrap_cache()
            self._wrap_tracker = AnsiCodeTracker()
            self._wrap_width = width
            self._wrap_padding_x = padding_x
            tail = text
        else:
            assert self._wrap_tracker is not None
            tail = text[len(self._wrap_prefix) :]

        tracker = self._wrap_tracker
        assert tracker is not None

        last_newline = tail.rfind("\n")
        if last_newline >= 0:
            complete = tail[:last_newline]
            for line in complete.split("\n"):
                wrapped = wrap_single_line(
                    tracker.get_active_codes() + line, content_width
                )
                self._wrap_lines.extend(
                    self._format_content_line(item, width, padding_x)
                    for item in wrapped
                )
                update_tracker_from_text(line, tracker)
            self._wrap_prefix += tail[: last_newline + 1]
            tail = tail[last_newline + 1 :]

        wrapped_tail = wrap_single_line(
            tracker.get_active_codes() + tail, content_width
        )
        return [
            *self._wrap_lines,
            *(
                self._format_content_line(item, width, padding_x)
                for item in wrapped_tail
            ),
        ]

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

        padding_x = max(0, min(self.padding_x, (width - 1) // 2))
        normalized_text = self.text
        if "\t" in normalized_text:
            normalized_text = normalized_text.replace("\t", "   ")
        content_width = max(1, width - padding_x * 2)
        content_lines = self._wrap_appended_text(normalized_text, width, content_width)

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

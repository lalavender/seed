"""Single-line text component truncated to the viewport width."""

from ..component import Component
from ..text.slice import truncate_to_width
from ..text.width import visible_width


class TruncatedText(Component):
    """Single-line text truncated to the viewport width."""

    def __init__(self, text: str, padding_x: int = 0, padding_y: int = 0) -> None:
        """Create a truncated text component with horizontal and vertical padding."""
        self.text = text
        self.padding_x = padding_x
        self.padding_y = padding_y

    def invalidate(self) -> None:
        """No cached state."""

    def render(self, width: int) -> list[str]:
        result: list[str] = []
        padding_x = max(0, min(self.padding_x, (width - 1) // 2))
        empty_line = " " * max(0, width)
        result.extend(empty_line for _ in range(self.padding_y))

        available_width = max(0, width - padding_x * 2)
        single_line_text = self.text
        newline_index = self.text.find("\n")
        if newline_index != -1:
            single_line_text = self.text[:newline_index]

        display_text = truncate_to_width(single_line_text, available_width)
        padding = " " * padding_x
        line_with_padding = padding + display_text + padding
        padding_needed = max(0, width - visible_width(line_with_padding))
        result.append(line_with_padding + " " * padding_needed)
        result.extend(empty_line for _ in range(self.padding_y))
        return result

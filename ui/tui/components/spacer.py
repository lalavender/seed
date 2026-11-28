"""Fixed-height spacer component."""

from ..component import Component


class Spacer(Component):
    """Render a fixed number of empty lines."""

    def __init__(self, lines: int = 1) -> None:
        """Create a spacer that renders ``lines`` empty lines."""
        self.lines = lines

    def set_lines(self, lines: int) -> None:
        self.lines = lines

    def invalidate(self) -> None:
        """No cached state."""

    def render(self, width: int) -> list[str]:
        return [""] * self.lines

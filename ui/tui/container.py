"""Container component."""

from contextlib import suppress

from .component import Component


class Container(Component):
    """Stack child components vertically."""

    def __init__(self) -> None:
        """Create an empty container."""
        self.children: list[Component] = []

    def add_child(self, component: Component) -> None:
        """Append ``component`` after the existing children."""
        self.children.append(component)

    def remove_child(self, component: Component) -> None:
        """Remove ``component``; do nothing when it is not a child."""
        with suppress(ValueError):
            self.children.remove(component)

    def clear(self) -> None:
        self.children = []

    def invalidate(self) -> None:
        for child in self.children:
            invalidate = getattr(child, "invalidate", None)
            if callable(invalidate):
                invalidate()

    def render(self, width: int) -> list[str]:
        lines: list[str] = []
        for child in self.children:
            lines.extend(child.render(width))
        return lines

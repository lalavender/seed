"""Box container with padding and an optional background."""

from collections.abc import Callable
from dataclasses import dataclass

from ..component import Component
from ..text.width import visible_width
from ..text.wrap import apply_background_to_line


@dataclass(slots=True)
class _RenderCache:
    child_lines: list[str]
    width: int
    bg_sample: str | None
    lines: list[str]


class Box(Component):
    """Container that applies padding and an optional background to children."""

    def __init__(
        self,
        padding_x: int = 1,
        padding_y: int = 1,
        bg_fn: Callable[[str], str] | None = None,
    ) -> None:
        """Create a box with the given padding and background function."""
        self.children: list[Component] = []
        self.padding_x = padding_x
        self.padding_y = padding_y
        self.bg_fn = bg_fn
        self._cache: _RenderCache | None = None

    def add_child(self, component: Component) -> None:
        self.children.append(component)
        self._cache = None

    def remove_child(self, component: Component) -> None:
        try:
            self.children.remove(component)
        except ValueError:
            return
        self._cache = None

    def clear(self) -> None:
        self.children = []
        self._cache = None

    def set_bg_fn(self, bg_fn: Callable[[str], str] | None) -> None:
        self.bg_fn = bg_fn

    def invalidate(self) -> None:
        self._cache = None
        for child in self.children:
            invalidate = getattr(child, "invalidate", None)
            if callable(invalidate):
                invalidate()

    def _match_cache(
        self, width: int, child_lines: list[str], bg_sample: str | None
    ) -> bool:
        cache = self._cache
        return (
            cache is not None
            and cache.width == width
            and cache.bg_sample == bg_sample
            and len(cache.child_lines) == len(child_lines)
            and all(
                old == new
                for old, new in zip(cache.child_lines, child_lines, strict=True)
            )
        )

    def render(self, width: int) -> list[str]:
        if not self.children:
            return []

        content_width = max(1, width - self.padding_x * 2)
        left_pad = " " * self.padding_x

        child_lines = [
            left_pad + line
            for child in self.children
            for line in child.render(content_width)
        ]

        if not child_lines:
            return []

        bg_sample = self.bg_fn("test") if self.bg_fn is not None else None
        if self._match_cache(width, child_lines, bg_sample):
            assert self._cache is not None
            return self._cache.lines

        result = [self._apply_bg("", width) for _ in range(self.padding_y)]
        result.extend(self._apply_bg(line, width) for line in child_lines)
        result.extend(self._apply_bg("", width) for _ in range(self.padding_y))

        self._cache = _RenderCache(child_lines, width, bg_sample, result)
        return result

    def _apply_bg(self, line: str, width: int) -> str:
        pad_needed = max(0, width - visible_width(line))
        padded = line + " " * pad_needed
        if self.bg_fn is not None:
            return apply_background_to_line(padded, width, self.bg_fn)
        return padded

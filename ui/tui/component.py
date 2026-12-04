"""Component interfaces."""

from typing import Protocol, TypeGuard, runtime_checkable

CURSOR_MARKER = "\x1b_pi:c\x07"
"""Zero-width APC sequence marking the hardware cursor position."""


@runtime_checkable
class Component(Protocol):
    """Renderable UI element."""

    def render(self, width: int) -> list[str]:
        """Render the component to lines for ``width`` columns."""
        ...

    def invalidate(self) -> None:
        """Drop cached rendering state."""
        ...


@runtime_checkable
class Focusable(Protocol):
    """Component that can receive focus and a hardware cursor."""

    focused: bool


@runtime_checkable
class FocusSettable(Protocol):
    """Focusable component with an explicit focus setter."""

    def set_focused(self, focused: bool) -> None:
        """Update focus state."""
        ...


def is_focusable(component: object) -> TypeGuard[Focusable]:
    """Return whether ``component`` implements :class:`Focusable`."""
    return component is not None and hasattr(component, "focused")

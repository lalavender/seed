"""自适应宽度的边框组件。"""

from collections.abc import Callable

from coding_agent.modes.interactive.theme.theme import theme
from ui.tui import Component


class DynamicBorder(Component):
    """Dynamic border component that adjusts to viewport width.

    Note: when used from extensions loaded dynamically, the global ``theme`` may
    not be available; always pass an explicit color function when using
    ``DynamicBorder`` in components exported for extension use.
    """

    def __init__(self, color: Callable[[str], str] | None = None) -> None:
        if color is None:

            def default_color(text: str) -> str:
                return theme.fg("border", text)

            color = default_color
        self.color = color

    def invalidate(self) -> None:
        """当前没有缓存状态需要失效。"""

    def render(self, width: int) -> list[str]:
        """渲染一条占满当前宽度的边框。"""
        return [self.color("─" * max(1, width))]

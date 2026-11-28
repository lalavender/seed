"""thinking level 选择器。"""

from collections.abc import Callable
from typing import cast

from agent import ThinkingLevel
from ui.tui import Container, SelectItem, SelectList, SelectListLayoutOptions

from ..theme.theme import get_select_list_theme
from .dynamic_border import DynamicBorder

THINKING_SELECT_LIST_LAYOUT = SelectListLayoutOptions(
    min_primary_column_width=12,
    max_primary_column_width=32,
)

LEVEL_DESCRIPTIONS: dict[ThinkingLevel, str] = {
    "off": "No reasoning",
    "minimal": "Very brief reasoning (~1k tokens)",
    "low": "Light reasoning (~2k tokens)",
    "medium": "Moderate reasoning (~8k tokens)",
    "high": "Deep reasoning (~16k tokens)",
    "xhigh": "Maximum reasoning (~32k tokens)",
}


class ThinkingSelectorComponent(Container):
    """带边框的 thinking level 选择器。"""

    def __init__(
        self,
        current_level: ThinkingLevel,
        available_levels: list[ThinkingLevel],
        on_select: Callable[[ThinkingLevel], None],
        on_cancel: Callable[[], None],
    ) -> None:
        super().__init__()

        thinking_levels = [
            SelectItem(value=level, label=level, description=LEVEL_DESCRIPTIONS[level])
            for level in available_levels
        ]

        # Add top border
        self.add_child(DynamicBorder())

        # Create selector
        self.select_list = SelectList(
            thinking_levels,
            len(thinking_levels),
            get_select_list_theme(),
            THINKING_SELECT_LIST_LAYOUT,
        )

        # Preselect current level
        current_index = next(
            (
                i
                for i, item in enumerate(thinking_levels)
                if item.value == current_level
            ),
            -1,
        )
        if current_index != -1:
            self.select_list.set_selected_index(current_index)

        def select(item: SelectItem) -> None:
            # 选项值来自上面的 available_levels，运行时一定是 ThinkingLevel。
            on_select(cast(ThinkingLevel, item.value))

        def cancel() -> None:
            on_cancel()

        self.select_list.on_select = select
        self.select_list.on_cancel = cancel

        self.add_child(self.select_list)

        # Add bottom border
        self.add_child(DynamicBorder())

    def get_select_list(self) -> SelectList:
        """返回底层选择列表。"""
        return self.select_list

"""显示/隐藏图片的选择器。"""

from collections.abc import Callable

from ui.tui import Container, SelectItem, SelectList, SelectListLayoutOptions

from ..theme.theme import get_select_list_theme
from .dynamic_border import DynamicBorder

SHOW_IMAGES_SELECT_LIST_LAYOUT = SelectListLayoutOptions(
    min_primary_column_width=12,
    max_primary_column_width=32,
)


class ShowImagesSelectorComponent(Container):
    """带边框的“是否显示图片”选择器。"""

    def __init__(
        self,
        current_value: bool,
        on_select: Callable[[bool], None],
        on_cancel: Callable[[], None],
    ) -> None:
        super().__init__()

        items = [
            SelectItem(
                value="yes", label="Yes", description="Show images inline in terminal"
            ),
            SelectItem(
                value="no", label="No", description="Show text placeholder instead"
            ),
        ]

        # Add top border
        self.add_child(DynamicBorder())

        # Create selector
        self.select_list = SelectList(
            items, 5, get_select_list_theme(), SHOW_IMAGES_SELECT_LIST_LAYOUT
        )

        # Preselect current value
        self.select_list.set_selected_index(0 if current_value else 1)

        def select(item: SelectItem) -> None:
            on_select(item.value == "yes")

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

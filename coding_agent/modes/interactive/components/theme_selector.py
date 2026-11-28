"""主题选择器。"""

from collections.abc import Callable

from ui.tui import Container, SelectItem, SelectList, SelectListLayoutOptions

from ..theme.theme import get_available_themes, get_select_list_theme
from .dynamic_border import DynamicBorder

THEME_SELECT_LIST_LAYOUT = SelectListLayoutOptions(
    min_primary_column_width=12,
    max_primary_column_width=32,
)


class ThemeSelectorComponent(Container):
    """带预览功能的主题选择器。"""

    def __init__(
        self,
        current_theme: str,
        on_select: Callable[[str], None],
        on_cancel: Callable[[], None],
        on_preview: Callable[[str], None],
    ) -> None:
        super().__init__()
        self.on_preview = on_preview

        # Get available themes and create select items
        themes = get_available_themes()
        theme_items = [
            SelectItem(
                value=name,
                label=name,
                description="(current)" if name == current_theme else None,
            )
            for name in themes
        ]

        # Add top border
        self.add_child(DynamicBorder())

        # Create selector
        self.select_list = SelectList(
            theme_items, 10, get_select_list_theme(), THEME_SELECT_LIST_LAYOUT
        )

        # Preselect current theme
        current_index = themes.index(current_theme) if current_theme in themes else -1
        if current_index != -1:
            self.select_list.set_selected_index(current_index)

        def select(item: SelectItem) -> None:
            on_select(item.value)

        def cancel() -> None:
            on_cancel()

        def selection_change(item: SelectItem) -> None:
            self.on_preview(item.value)

        self.select_list.on_select = select
        self.select_list.on_cancel = cancel
        self.select_list.on_selection_change = selection_change

        self.add_child(self.select_list)

        # Add bottom border
        self.add_child(DynamicBorder())

    def get_select_list(self) -> SelectList:
        """返回底层选择列表。"""
        return self.select_list

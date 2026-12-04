"""Selectable list component with optional two-column descriptions."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from ..component import Component
from ..input.keybindings import get_keybindings
from ..text.slice import truncate_to_width
from ..text.width import visible_width

DEFAULT_PRIMARY_COLUMN_WIDTH = 32
PRIMARY_COLUMN_GAP = 2
MIN_DESCRIPTION_WIDTH = 10


def normalize_to_single_line(text: str) -> str:
    """Replace every newline run with a single space."""
    return re.sub(r"[\r\n]+", " ", text).strip()


def clamp(value: int, minimum: int, maximum: int) -> int:
    """Clamp ``value`` to the inclusive ``minimum``/``maximum`` range."""
    return max(minimum, min(value, maximum))


@dataclass(slots=True)
class SelectItem:
    """One selectable row: value, display label, and optional description."""

    value: str
    label: str
    description: str | None = None


class SelectListTheme(Protocol):
    """Theme callbacks for rows and list chrome."""

    @property
    def selected_text(self) -> Callable[[str], str]: ...

    @property
    def description(self) -> Callable[[str], str]: ...

    @property
    def scroll_info(self) -> Callable[[str], str]: ...

    @property
    def no_match(self) -> Callable[[str], str]: ...


@dataclass(slots=True)
class SelectListTruncatePrimaryContext:
    """Inputs passed to a custom primary-column truncator."""

    text: str
    max_width: int
    column_width: int
    item: SelectItem
    is_selected: bool


@dataclass(slots=True)
class SelectListLayoutOptions:
    """Width bounds and truncation hook for the primary column."""

    min_primary_column_width: int | None = None
    max_primary_column_width: int | None = None
    truncate_primary: Callable[[SelectListTruncatePrimaryContext], str] | None = None


class SelectList(Component):
    """Keyboard-driven list that renders a window of visible items."""

    def __init__(
        self,
        items: list[SelectItem],
        max_visible: int,
        theme: SelectListTheme,
        layout: SelectListLayoutOptions | None = None,
    ) -> None:
        """Create a list with a visible window and optional column layout."""
        self.items = items
        self.filtered_items = items
        self.selected_index = 0
        self.max_visible = max_visible
        self.theme = theme
        self.layout = layout or SelectListLayoutOptions()
        self._select_listeners: list[Callable[[SelectItem], None]] = []
        self._cancel_listeners: list[Callable[[], None]] = []
        self._selection_change_listeners: list[Callable[[SelectItem], None]] = []

    @property
    def on_select(self) -> Callable[[SelectItem], None] | None:
        """Current select listener, if any."""
        return self._select_listeners[0] if self._select_listeners else None

    def set_on_select(self, listener: Callable[[SelectItem], None] | None) -> None:
        """Replace the select listener."""
        self._select_listeners = [listener] if listener is not None else []

    @property
    def on_cancel(self) -> Callable[[], None] | None:
        """Current cancel listener, if any."""
        return self._cancel_listeners[0] if self._cancel_listeners else None

    def set_on_cancel(self, listener: Callable[[], None] | None) -> None:
        """Replace the cancel listener."""
        self._cancel_listeners = [listener] if listener is not None else []

    @property
    def on_selection_change(self) -> Callable[[SelectItem], None] | None:
        """Current selection-change listener, if any."""
        return (
            self._selection_change_listeners[0]
            if self._selection_change_listeners
            else None
        )

    def set_on_selection_change(
        self, listener: Callable[[SelectItem], None] | None
    ) -> None:
        """Replace the selection-change listener."""
        self._selection_change_listeners = [listener] if listener is not None else []

    def set_selected_index(self, index: int) -> None:
        self.selected_index = max(0, min(index, len(self.filtered_items) - 1))

    def invalidate(self) -> None:
        """No cached state."""

    def render(self, width: int) -> list[str]:
        lines: list[str] = []
        if not self.filtered_items:
            lines.append(
                truncate_to_width(self.theme.no_match("  No matching commands"), width)
            )
            return lines

        primary_width = self.get_primary_column_width()
        start_index, end_index = self.get_visible_range()

        for i in range(start_index, end_index):
            item = self.filtered_items[i]
            is_selected = i == self.selected_index
            description = (
                normalize_to_single_line(item.description) if item.description else None
            )
            lines.append(
                self.render_item(item, is_selected, width, description, primary_width)
            )

        if start_index > 0 or end_index < len(self.filtered_items):
            scroll_text = f"  ({self.selected_index + 1}/{len(self.filtered_items)})"
            lines.append(
                self.theme.scroll_info(truncate_to_width(scroll_text, width - 2, ""))
            )
        return lines

    def get_visible_range(self) -> tuple[int, int]:
        """Return the inclusive-exclusive range of currently rendered items."""
        if not self.filtered_items or self.max_visible <= 0:
            return 0, 0
        start = max(
            0,
            min(
                self.selected_index - self.max_visible // 2,
                len(self.filtered_items) - self.max_visible,
            ),
        )
        return start, min(start + self.max_visible, len(self.filtered_items))

    def handle_double_click(self, _x: int, y: int, _width: int) -> bool:
        """Select and confirm the double-clicked row."""
        start, end = self.get_visible_range()
        if not 0 <= y < end - start:
            return False
        index = start + y
        if index != self.selected_index:
            self.selected_index = index
            self.notify_selection_change()
        item = self.get_selected_item()
        if item is not None:
            for listener in self._select_listeners:
                listener(item)
        return True

    def handle_input(self, key_data: str) -> None:
        kb = get_keybindings()
        if kb.matches(key_data, "tui.select.up"):
            if not self.filtered_items:
                return
            self.selected_index = (
                len(self.filtered_items) - 1
                if self.selected_index == 0
                else self.selected_index - 1
            )
            self.notify_selection_change()
        elif kb.matches(key_data, "tui.select.down"):
            if not self.filtered_items:
                return
            self.selected_index = (
                0
                if self.selected_index >= len(self.filtered_items) - 1
                else self.selected_index + 1
            )
            self.notify_selection_change()
        elif kb.matches(key_data, "tui.select.confirm"):
            item = self.get_selected_item()
            if item is not None:
                for listener in self._select_listeners:
                    listener(item)
        elif kb.matches(key_data, "tui.select.cancel"):
            for listener in self._cancel_listeners:
                listener()

    def render_item(
        self,
        item: SelectItem,
        is_selected: bool,
        width: int,
        description_single_line: str | None,
        primary_column_width: int,
    ) -> str:
        prefix = "→ " if is_selected else "  "
        prefix_width = visible_width(prefix)

        if description_single_line and width > 40:
            effective_width = max(
                1, min(primary_column_width, width - prefix_width - 4)
            )
            max_primary_width = max(1, effective_width - PRIMARY_COLUMN_GAP)
            truncated_value = self.truncate_primary(
                item, is_selected, max_primary_width, effective_width
            )
            truncated_width = visible_width(truncated_value)
            spacing = " " * max(1, effective_width - truncated_width)
            description_start = prefix_width + truncated_width + len(spacing)
            remaining_width = width - description_start - 2

            if remaining_width > MIN_DESCRIPTION_WIDTH:
                truncated_desc = truncate_to_width(
                    description_single_line, remaining_width, ""
                )
                if is_selected:
                    return truncate_to_width(
                        self.theme.selected_text(
                            f"{prefix}{truncated_value}{spacing}{truncated_desc}"
                        ),
                        width,
                    )
                return truncate_to_width(
                    prefix
                    + truncated_value
                    + self.theme.description(spacing + truncated_desc),
                    width,
                )

        max_width = max(0, width - prefix_width - 2)
        truncated_value = self.truncate_primary(item, is_selected, max_width, max_width)
        if is_selected:
            return truncate_to_width(
                self.theme.selected_text(f"{prefix}{truncated_value}"), width
            )
        return truncate_to_width(prefix + truncated_value, width)

    def get_primary_column_width(self) -> int:
        minimum, maximum = self.get_primary_column_bounds()
        widest = max(
            (
                visible_width(self.get_display_value(item)) + PRIMARY_COLUMN_GAP
                for item in self.filtered_items
            ),
            default=0,
        )
        return clamp(widest, minimum, maximum)

    def get_primary_column_bounds(self) -> tuple[int, int]:
        raw_min = (
            self.layout.min_primary_column_width
            if self.layout.min_primary_column_width is not None
            else (
                self.layout.max_primary_column_width
                if self.layout.max_primary_column_width is not None
                else DEFAULT_PRIMARY_COLUMN_WIDTH
            )
        )
        raw_max = (
            self.layout.max_primary_column_width
            if self.layout.max_primary_column_width is not None
            else (
                self.layout.min_primary_column_width
                if self.layout.min_primary_column_width is not None
                else DEFAULT_PRIMARY_COLUMN_WIDTH
            )
        )
        return max(1, min(raw_min, raw_max)), max(1, max(raw_min, raw_max))

    def truncate_primary(
        self, item: SelectItem, is_selected: bool, max_width: int, column_width: int
    ) -> str:
        display_value = self.get_display_value(item)
        if self.layout.truncate_primary is not None:
            truncated = self.layout.truncate_primary(
                SelectListTruncatePrimaryContext(
                    text=display_value,
                    max_width=max_width,
                    column_width=column_width,
                    item=item,
                    is_selected=is_selected,
                )
            )
        else:
            truncated = truncate_to_width(display_value, max_width, "")
        return truncate_to_width(truncated, max_width, "")

    def get_display_value(self, item: SelectItem) -> str:
        return item.label or item.value

    def notify_selection_change(self) -> None:
        item = self.get_selected_item()
        if item is not None:
            for listener in self._selection_change_listeners:
                listener(item)

    def get_selected_item(self) -> SelectItem | None:
        if 0 <= self.selected_index < len(self.filtered_items):
            return self.filtered_items[self.selected_index]
        return None

"""Settings list component with optional search."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from ..component import Component
from ..input.keybindings import get_keybindings
from ..text.fuzzy import fuzzy_filter
from ..text.slice import truncate_to_width
from ..text.width import visible_width
from ..text.wrap import wrap_text_with_ansi
from .input import Input


@dataclass(slots=True)
class SettingItem:
    """One setting row with its value and optional cycling or submenu."""

    id: str
    label: str
    current_value: str
    description: str | None = None
    values: list[str] | None = None
    submenu: Callable[[str, Callable[[str | None], None]], Component] | None = None


class SettingsListTheme(Protocol):
    """Theme callbacks for labels, values, hints, and descriptions."""

    @property
    def label(self) -> Callable[[str, bool], str]: ...

    @property
    def value(self) -> Callable[[str, bool], str]: ...

    @property
    def description(self) -> Callable[[str], str]: ...

    @property
    def cursor(self) -> str: ...

    @property
    def hint(self) -> Callable[[str], str]: ...


@dataclass(slots=True)
class SettingsListOptions:
    """Behaviour switches for the settings list."""

    enable_search: bool = False


class SettingsList(Component):
    """List of settings with change, cancel, and optional search handlers."""

    def __init__(
        self,
        items: list[SettingItem],
        max_visible: int,
        theme: SettingsListTheme,
        on_change: Callable[[str, str], None],
        on_cancel: Callable[[], None],
        options: SettingsListOptions | None = None,
    ) -> None:
        """Create a settings list with a visible window and search option."""
        self.items = items
        self.filtered_items = items
        self.theme = theme
        self.selected_index = 0
        self.max_visible = max_visible
        self.on_change = on_change
        self.on_cancel = on_cancel
        self.search_enabled = options.enable_search if options is not None else False
        self.search_input: Input | None = Input() if self.search_enabled else None
        self.submenu_component: Component | None = None
        self.submenu_item_index: int | None = None

    def invalidate(self) -> None:
        if self.submenu_component is not None:
            invalidate = getattr(self.submenu_component, "invalidate", None)
            if callable(invalidate):
                invalidate()

    def render(self, width: int) -> list[str]:
        if self.submenu_component is not None:
            return self.submenu_component.render(width)
        return self.render_main_list(width)

    def render_main_list(self, width: int) -> list[str]:
        lines: list[str] = []
        if self.search_enabled and self.search_input is not None:
            lines.extend(self.search_input.render(width))
            lines.append("")

        if not self.items:
            lines.append(self.theme.hint("  No settings available"))
            if self.search_enabled:
                self.add_hint_line(lines, width)
            return lines

        display_items = self.filtered_items if self.search_enabled else self.items
        if not display_items:
            lines.append(
                truncate_to_width(self.theme.hint("  No matching settings"), width)
            )
            self.add_hint_line(lines, width)
            return lines

        if self.max_visible <= 0:
            self.add_hint_line(lines, width)
            return lines

        start_index = max(
            0,
            min(
                self.selected_index - self.max_visible // 2,
                len(display_items) - self.max_visible,
            ),
        )
        end_index = min(start_index + self.max_visible, len(display_items))
        max_label_width = min(30, max(visible_width(item.label) for item in self.items))

        for i in range(start_index, end_index):
            item = display_items[i]
            is_selected = i == self.selected_index
            prefix = self.theme.cursor if is_selected else "  "
            prefix_width = visible_width(prefix)

            label_padded = item.label + " " * max(
                0, max_label_width - visible_width(item.label)
            )
            label_text = self.theme.label(label_padded, is_selected)

            separator = "  "
            used_width = prefix_width + max_label_width + visible_width(separator)
            value_max_width = width - used_width - 2
            value_text = self.theme.value(
                truncate_to_width(item.current_value, value_max_width, ""), is_selected
            )
            lines.append(
                truncate_to_width(prefix + label_text + separator + value_text, width)
            )

        if start_index > 0 or end_index < len(display_items):
            scroll_text = f"  ({self.selected_index + 1}/{len(display_items)})"
            lines.append(self.theme.hint(truncate_to_width(scroll_text, width - 2, "")))

        selected_item = (
            display_items[self.selected_index]
            if self.selected_index < len(display_items)
            else None
        )
        if selected_item is not None and selected_item.description:
            lines.append("")
            lines.extend(
                truncate_to_width(
                    self.theme.description(f"  {line}"),
                    width,
                )
                for line in wrap_text_with_ansi(
                    selected_item.description, max(1, width - 4)
                )
            )

        self.add_hint_line(lines, width)
        return lines

    def handle_input(self, data: str) -> None:
        if self.submenu_component is not None:
            handler = getattr(self.submenu_component, "handle_input", None)
            if callable(handler):
                handler(data)
            return

        kb = get_keybindings()
        display_items = self.filtered_items if self.search_enabled else self.items
        if kb.matches(data, "tui.select.up"):
            if not display_items:
                return
            self.selected_index = (
                len(display_items) - 1
                if self.selected_index == 0
                else self.selected_index - 1
            )
        elif kb.matches(data, "tui.select.down"):
            if not display_items:
                return
            self.selected_index = (
                0
                if self.selected_index == len(display_items) - 1
                else self.selected_index + 1
            )
        elif kb.matches(data, "tui.select.confirm") or data == " ":
            self.activate_item()
        elif kb.matches(data, "tui.select.cancel"):
            self.on_cancel()
        elif self.search_enabled and self.search_input is not None:
            sanitized = data.replace(" ", "")
            if not sanitized:
                return
            self.search_input.handle_input(sanitized)
            self.apply_filter(self.search_input.get_value())

    def activate_item(self) -> None:
        display_items = self.filtered_items if self.search_enabled else self.items
        if self.selected_index >= len(display_items):
            return
        item = display_items[self.selected_index]
        if item.submenu is not None:
            self.submenu_item_index = self.selected_index

            def done(selected_value: str | None = None) -> None:
                if selected_value is not None:
                    item.current_value = selected_value
                    self.on_change(item.id, selected_value)
                self.close_submenu()

            self.submenu_component = item.submenu(item.current_value, done)
        elif item.values:
            current_index = (
                item.values.index(item.current_value)
                if item.current_value in item.values
                else -1
            )
            next_index = (current_index + 1) % len(item.values)
            new_value = item.values[next_index]
            item.current_value = new_value
            self.on_change(item.id, new_value)

    def close_submenu(self) -> None:
        self.submenu_component = None
        if self.submenu_item_index is not None:
            self.selected_index = self.submenu_item_index
            self.submenu_item_index = None

    def apply_filter(self, query: str) -> None:
        self.filtered_items = fuzzy_filter(self.items, query, lambda item: item.label)
        self.selected_index = 0

    def add_hint_line(self, lines: list[str], width: int) -> None:
        lines.append("")
        hint = (
            "  Type to search · Enter/Space to change · Esc to cancel"
            if self.search_enabled
            else "  Enter/Space to change · Esc to cancel"
        )
        lines.append(truncate_to_width(self.theme.hint(hint), width))

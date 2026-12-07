"""scoped 模型选择器。"""

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from typing import TypedDict

from ai import Model
from coding_agent.keybinding_hints import key_text
from coding_agent.theme import theme
from ui.tui import (
    Container,
    Focusable,
    Input,
    Key,
    Spacer,
    Text,
    fuzzy_filter,
    get_keybindings,
    matches_key,
)

from ...model_search import get_model_search_text
from ..layout.dynamic_border import DynamicBorder

# EnabledIds: None = all enabled (no filter), list[str] = explicit ordered list
EnabledIds = list[str] | None


def is_enabled(enabled_ids: EnabledIds, id: str) -> bool:
    return enabled_ids is None or id in enabled_ids


def toggle(enabled_ids: EnabledIds, id: str) -> EnabledIds:
    if enabled_ids is None:
        return [id]  # First toggle: start with only this one
    index = enabled_ids.index(id) if id in enabled_ids else -1
    if index >= 0:
        return [*enabled_ids[:index], *enabled_ids[index + 1 :]]
    return [*enabled_ids, id]


def enable_all(
    enabled_ids: EnabledIds, all_ids: list[str], target_ids: list[str] | None = None
) -> EnabledIds:
    if enabled_ids is None:
        return None  # Already all enabled
    targets = target_ids if target_ids is not None else all_ids
    result = list(enabled_ids)
    for id in targets:
        if id not in result:
            result.append(id)
    return None if len(result) == len(all_ids) else result


def clear_all(
    enabled_ids: EnabledIds, all_ids: list[str], target_ids: list[str] | None = None
) -> EnabledIds:
    if enabled_ids is None:
        return (
            [id for id in all_ids if id not in target_ids]
            if target_ids is not None
            else []
        )
    targets = set(target_ids if target_ids is not None else enabled_ids)
    return [id for id in enabled_ids if id not in targets]


def move(enabled_ids: EnabledIds, id: str, delta: int) -> EnabledIds:
    if enabled_ids is None:
        return None
    list_ids = list(enabled_ids)
    index = list_ids.index(id) if id in list_ids else -1
    if index < 0:
        return list_ids
    new_index = index + delta
    if new_index < 0 or new_index >= len(list_ids):
        return list_ids
    result = list(list_ids)
    result[index], result[new_index] = result[new_index], result[index]
    return result


def get_sorted_ids(enabled_ids: EnabledIds, all_ids: list[str]) -> list[str]:
    if enabled_ids is None:
        return all_ids
    enabled_set = set(enabled_ids)
    return [*enabled_ids, *[id for id in all_ids if id not in enabled_set]]


class ScopedModelItem(TypedDict):
    fullId: str
    model: Model
    enabled: bool


class ModelsConfig(TypedDict, total=False):
    allModels: list[Model]
    enabledModelIds: list[str] | None


class ModelsCallbacks(TypedDict, total=False):
    # Called whenever the enabled model set or order changes (session-only, no persist)
    onChange: Callable[[list[str] | None], None | Awaitable[None]]
    # Called when user wants to persist current selection to settings
    onPersist: Callable[[list[str] | None], None | Awaitable[None]]
    onCancel: Callable[[], None]


class ScopedModelsSelectorComponent(Container, Focusable):
    """Component for enabling/disabling models for Ctrl+P cycling.

    Changes are session-only until explicitly persisted with Ctrl+S.
    """

    def __init__(self, config: ModelsConfig, callbacks: ModelsCallbacks) -> None:
        super().__init__()
        self.callbacks = callbacks

        self.focused = False
        self.modelsById: dict[str, Model] = {}
        self.all_ids: list[str] = []
        self.enabled_ids: EnabledIds = None
        self.filtered_items: list[ScopedModelItem] = []
        self.selected_index = 0

        for model in config.get("allModels") or []:
            full_id = f"{model['provider']}/{model['id']}"
            self.modelsById[full_id] = model
            self.all_ids.append(full_id)

        enabled_model_ids = config.get("enabledModelIds")
        self.enabled_ids = (
            None if enabled_model_ids is None else list(enabled_model_ids)
        )
        self.filtered_items = self.build_items()

        self.max_visible = 8
        self.isDirty = False

        # Header
        self.add_child(DynamicBorder())
        self.add_child(Spacer(1))
        self.add_child(
            Text(theme.fg("accent", theme.bold("Model Configuration")), 0, 0)
        )
        self.add_child(
            Text(
                theme.fg(
                    "muted",
                    f"Session-only. {key_text('app.models.save')} to save to settings.",
                ),
                0,
                0,
            )
        )
        self.add_child(Spacer(1))

        # Search input
        self.search_input = Input()
        self.add_child(self.search_input)
        self.add_child(Spacer(1))

        # List container
        self.listContainer = Container()
        self.add_child(self.listContainer)

        # Footer hint
        self.add_child(Spacer(1))
        self.footerText = Text(self.get_footer_text(), 0, 0)
        self.add_child(self.footerText)

        self.add_child(DynamicBorder())
        self.update_list()

    def build_items(self) -> list[ScopedModelItem]:
        # Filter out IDs that no longer have a corresponding model (e.g., after logout)
        items: list[ScopedModelItem] = []
        for id in get_sorted_ids(self.enabled_ids, self.all_ids):
            model = self.modelsById.get(id)
            if model is None:
                continue
            items.append(
                {
                    "fullId": id,
                    "model": model,
                    "enabled": is_enabled(self.enabled_ids, id),
                }
            )
        return items

    def get_footer_text(self) -> str:
        enabled_count = (
            len(self.enabled_ids) if self.enabled_ids is not None else len(self.all_ids)
        )
        all_enabled = self.enabled_ids is None
        count_text = (
            "all enabled"
            if all_enabled
            else f"{enabled_count}/{len(self.all_ids)} enabled"
        )
        parts = [
            f"{key_text('tui.select.confirm')} toggle",
            f"{key_text('app.models.enableAll')} all",
            f"{key_text('app.models.clearAll')} clear",
            f"{key_text('app.models.toggleProvider')} provider",
            f"{key_text('app.models.reorderUp')}/{key_text('app.models.reorderDown')} reorder",
            f"{key_text('app.models.save')} save",
            count_text,
        ]
        return (
            theme.fg("dim", f"  {' · '.join(parts)} ")
            + theme.fg("warning", "(unsaved)")
            if self.isDirty
            else theme.fg("dim", f"  {' · '.join(parts)}")
        )

    def refresh(self) -> None:
        query = self.search_input.get_value()
        items = self.build_items()
        self.filtered_items = (
            fuzzy_filter(
                items,
                query,
                lambda i: get_model_search_text(
                    {
                        "id": i["model"]["id"],
                        "provider": i["model"]["provider"],
                        "name": i["model"]["name"],
                    }
                ),
            )
            if query
            else items
        )
        self.selected_index = min(
            self.selected_index, max(0, len(self.filtered_items) - 1)
        )
        self.update_list()
        self.footerText.set_text(self.get_footer_text())

    def notify_change(self) -> None:
        result = self.callbacks["onChange"](
            None if self.enabled_ids is None else list(self.enabled_ids)
        )
        if inspect.isawaitable(result):
            self._schedule(result)

    @staticmethod
    def _schedule(awaitable: Awaitable[None]) -> None:
        async def run() -> None:
            await awaitable

        try:
            asyncio.get_running_loop().create_task(run())
        except RuntimeError:
            asyncio.run(run())

    def update_list(self) -> None:
        self.listContainer.clear()

        if len(self.filtered_items) == 0:
            self.listContainer.add_child(
                Text(theme.fg("muted", "  No matching models"), 0, 0)
            )
            return

        start_index = max(
            0,
            min(
                self.selected_index - self.max_visible // 2,
                len(self.filtered_items) - self.max_visible,
            ),
        )
        end_index = min(start_index + self.max_visible, len(self.filtered_items))
        all_enabled = self.enabled_ids is None

        for i in range(start_index, end_index):
            item = self.filtered_items[i]
            is_selected = i == self.selected_index
            prefix = theme.fg("accent", "→ ") if is_selected else "  "
            model_text = (
                theme.fg("accent", item["model"]["id"])
                if is_selected
                else item["model"]["id"]
            )
            provider_badge = theme.fg("muted", f" [{item['model']['provider']}]")
            status = (
                ""
                if all_enabled
                else (
                    theme.fg("success", " ✓")
                    if item["enabled"]
                    else theme.fg("dim", " ✗")
                )
            )
            self.listContainer.add_child(
                Text(f"{prefix}{model_text}{provider_badge}{status}", 0, 0)
            )

        # Add scroll indicator if needed
        if start_index > 0 or end_index < len(self.filtered_items):
            self.listContainer.add_child(
                Text(
                    theme.fg(
                        "muted",
                        f"  ({self.selected_index + 1}/{len(self.filtered_items)})",
                    ),
                    0,
                    0,
                )
            )

        if len(self.filtered_items) > 0:
            selected = self.filtered_items[self.selected_index]
            self.listContainer.add_child(Spacer(1))
            self.listContainer.add_child(
                Text(
                    theme.fg("muted", f"  Model Name: {selected['model']['name']}"),
                    0,
                    0,
                )
            )

    def handle_input(self, data: str) -> None:
        kb = get_keybindings()

        # Navigation
        if kb.matches(data, "tui.select.up"):
            if len(self.filtered_items) == 0:
                return
            self.selected_index = (
                len(self.filtered_items) - 1
                if self.selected_index == 0
                else self.selected_index - 1
            )
            self.update_list()
            return
        if kb.matches(data, "tui.select.down"):
            if len(self.filtered_items) == 0:
                return
            self.selected_index = (
                0
                if self.selected_index == len(self.filtered_items) - 1
                else self.selected_index + 1
            )
            self.update_list()
            return

        # Reorder enabled models
        reorder_up = kb.matches(data, "app.models.reorderUp")
        reorder_down = kb.matches(data, "app.models.reorderDown")
        if reorder_up or reorder_down:
            if self.enabled_ids is None:
                return
            item = (
                self.filtered_items[self.selected_index]
                if self.selected_index < len(self.filtered_items)
                else None
            )
            if item is not None and is_enabled(self.enabled_ids, item["fullId"]):
                delta = -1 if reorder_up else 1
                current_index = (
                    self.enabled_ids.index(item["fullId"])
                    if item["fullId"] in self.enabled_ids
                    else -1
                )
                new_index = current_index + delta
                # Only move if within bounds
                if 0 <= new_index < len(self.enabled_ids):
                    self.enabled_ids = move(self.enabled_ids, item["fullId"], delta)
                    self.isDirty = True
                    self.selected_index += delta
                    self.refresh()
                    self.notify_change()
            return

        # Toggle on Enter
        if kb.matches(data, "tui.select.confirm"):
            item = (
                self.filtered_items[self.selected_index]
                if self.selected_index < len(self.filtered_items)
                else None
            )
            if item is not None:
                self.enabled_ids = toggle(self.enabled_ids, item["fullId"])
                self.isDirty = True
                self.refresh()
                self.notify_change()
            return

        # Enable all (filtered if search active, otherwise all)
        if kb.matches(data, "app.models.enableAll"):
            target_ids = (
                [i["fullId"] for i in self.filtered_items]
                if self.search_input.get_value()
                else None
            )
            self.enabled_ids = enable_all(self.enabled_ids, self.all_ids, target_ids)
            self.isDirty = True
            self.refresh()
            self.notify_change()
            return

        # Clear all (filtered if search active, otherwise all)
        if kb.matches(data, "app.models.clearAll"):
            target_ids = (
                [i["fullId"] for i in self.filtered_items]
                if self.search_input.get_value()
                else None
            )
            self.enabled_ids = clear_all(self.enabled_ids, self.all_ids, target_ids)
            self.isDirty = True
            self.refresh()
            self.notify_change()
            return

        # Toggle provider of current item
        if kb.matches(data, "app.models.toggleProvider"):
            item = (
                self.filtered_items[self.selected_index]
                if self.selected_index < len(self.filtered_items)
                else None
            )
            if item is not None:
                provider = item["model"]["provider"]
                provider_ids = [
                    id
                    for id in self.all_ids
                    if self.modelsById[id]["provider"] == provider
                ]
                all_enabled = all(
                    is_enabled(self.enabled_ids, id) for id in provider_ids
                )
                self.enabled_ids = (
                    clear_all(self.enabled_ids, self.all_ids, provider_ids)
                    if all_enabled
                    else enable_all(self.enabled_ids, self.all_ids, provider_ids)
                )
                self.isDirty = True
                self.refresh()
                self.notify_change()
            return

        # Save/persist to settings
        if kb.matches(data, "app.models.save"):
            result = self.callbacks["onPersist"](
                None if self.enabled_ids is None else list(self.enabled_ids)
            )
            if inspect.isawaitable(result):
                self._schedule(result)
            self.isDirty = False
            self.footerText.set_text(self.get_footer_text())
            return

        # Ctrl+C - clear search or cancel if empty
        if matches_key(data, Key.ctrl("c")):
            if self.search_input.get_value():
                self.search_input.set_value("")
                self.refresh()
            else:
                self.callbacks["onCancel"]()
            return

        # Escape - cancel
        if matches_key(data, Key.escape):
            self.callbacks["onCancel"]()
            return

        # Pass everything else to search input
        self.search_input.handle_input(data)
        self.refresh()

    def get_search_input(self) -> Input:
        return self.search_input

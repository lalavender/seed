"""带搜索与 scope 切换的模型选择器。"""

import asyncio
from collections.abc import Callable
from functools import cmp_to_key
from typing import Any, Literal, TypedDict, cast

from ai import Model, models_are_equal
from ui.tui import (
    TUI,
    Container,
    Focusable,
    Input,
    Spacer,
    Text,
    fuzzy_filter,
    get_keybindings,
)

from ....core.model_registry import ModelRegistry
from ....core.settings_manager import SettingsManager
from ..model_search import get_model_selector_search_text
from ..theme.theme import theme
from .dynamic_border import DynamicBorder
from .keybinding_hints import key_hint


class ModelItem(TypedDict):
    """模型列表项。"""

    provider: str
    id: str
    model: Model


class ScopedModelItem(TypedDict, total=False):
    """带 thinking level 的 scoped 模型项。"""

    model: Model
    thinkingLevel: str


ModelScope = Literal["all", "scoped"]


class ModelSelectorComponent(Container, Focusable):
    """渲染带搜索与 scope 切换的模型选择器。"""

    def __init__(
        self,
        tui: TUI,
        current_model: Model | None,
        settings_manager: SettingsManager,
        model_registry: ModelRegistry,
        scoped_models: list[ScopedModelItem],
        on_select: Callable[[Model], Any],
        on_cancel: Callable[[], None],
        initial_search_input: str | None = None,
    ) -> None:
        super().__init__()

        self.focused = False
        self.search_input: Input

        self.listContainer: Container
        self.allModels: list[ModelItem] = []
        self.scopedModelItems: list[ModelItem] = []
        self.activeModels: list[ModelItem] = []
        self.filteredModels: list[ModelItem] = []
        self.selected_index: int = 0
        self.current_model = current_model
        self.settings_manager = settings_manager
        self.model_registry = model_registry
        self.onSelectCallback = on_select
        self.onCancelCallback = on_cancel
        self.error_message: str | None = None
        self.tui = tui
        self.scoped_models = scoped_models
        self.scope: ModelScope = "scoped" if len(scoped_models) > 0 else "all"
        self.scopeText: Text | None = None
        self.scopeHintText: Text | None = None

        # Add top border
        self.add_child(DynamicBorder())
        self.add_child(Spacer(1))

        # Add hint about model filtering
        if len(scoped_models) > 0:
            self.scopeText = Text(self.get_scope_text(), 0, 0)
            self.add_child(self.scopeText)
            self.scopeHintText = Text(self.get_scope_hint_text(), 0, 0)
            self.add_child(self.scopeHintText)
        else:
            hint_text = "Only showing models from configured providers. Use /login to add providers."
            self.add_child(Text(theme.fg("warning", hint_text), 0, 0))
        self.add_child(Spacer(1))

        # Create search input
        self.search_input = Input()
        if initial_search_input:
            self.search_input.set_value(initial_search_input)
        self.search_input.on_submit = self._on_search_submit  # type: ignore[reportAttributeAccessIssue]
        self.add_child(self.search_input)

        self.add_child(Spacer(1))

        # Create list container
        self.listContainer = Container()
        self.add_child(self.listContainer)

        self.add_child(Spacer(1))

        # Add bottom border
        self.add_child(DynamicBorder())

        # Load models and do initial render
        self._schedule_load(initial_search_input)

    def _on_search_submit(self, _value: str = "") -> None:
        """在搜索框按回车时选择当前模型。"""
        # Enter on search input selects the first filtered item
        if 0 <= self.selected_index < len(self.filteredModels):
            self.handle_select(self.filteredModels[self.selected_index]["model"])

    def _schedule_load(self, initial_search_input: str | None) -> None:
        """异步加载模型；没有事件循环时同步加载。"""

        async def run() -> None:
            await self.load_models()
            if initial_search_input:
                self.filter_models(initial_search_input)
            else:
                self.update_list()
            # Request re-render after models are loaded
            self.tui.request_render()

        try:
            asyncio.get_running_loop().create_task(run())
        except RuntimeError:
            # No running loop (e.g. a direct synchronous construction): load inline.
            asyncio.run(run())

    async def load_models(self) -> None:
        """刷新注册表并重建可用、scoped 与过滤后的模型列表。"""
        # Refresh to pick up any changes to models.json
        self.model_registry.refresh()

        # Check for models.json errors
        load_error = self.model_registry.get_error()
        if load_error:
            self.error_message = load_error

        # Load available models (built-in models still work even if models.json failed)
        try:
            available_models = await self.model_registry.get_available()
            models = [
                {"provider": model["provider"], "id": model["id"], "model": model}
                for model in available_models
            ]
        except Exception as error:  # noqa: BLE001 - parity with the TS catch
            self.allModels = []
            self.scopedModelItems = []
            self.activeModels = []
            self.filteredModels = []
            self.error_message = str(error)
            return

        self.allModels = self.sort_models(cast(list[ModelItem], models))
        refreshed_scoped: list[ScopedModelItem] = []
        for scoped in self.scoped_models:
            refreshed = self.model_registry.find(
                scoped["model"]["provider"], scoped["model"]["id"]
            )
            refreshed_scoped.append(
                {**scoped, "model": cast("Model", refreshed)} if refreshed else scoped
            )
        self.scoped_models = refreshed_scoped
        self.scopedModelItems = [
            {
                "provider": scoped["model"]["provider"],
                "id": scoped["model"]["id"],
                "model": scoped["model"],
            }
            for scoped in self.scoped_models
        ]
        self.activeModels = (
            self.scopedModelItems if self.scope == "scoped" else self.allModels
        )
        self.filteredModels = self.activeModels
        current_index = next(
            (
                i
                for i, item in enumerate(self.filteredModels)
                if models_are_equal(self.current_model, item["model"])
            ),
            -1,
        )
        self.selected_index = (
            current_index
            if current_index >= 0
            else min(self.selected_index, max(0, len(self.filteredModels) - 1))
        )

    def sort_models(self, models: list[ModelItem]) -> list[ModelItem]:
        """当前模型优先，其后按 provider 排序。"""
        sorted_models = list(models)

        # Sort: current model first, then by provider
        def compare(a: ModelItem, b: ModelItem) -> int:
            a_is_current = models_are_equal(self.current_model, a["model"])
            b_is_current = models_are_equal(self.current_model, b["model"])
            if a_is_current and not b_is_current:
                return -1
            if not a_is_current and b_is_current:
                return 1
            return (
                -1
                if a["provider"] < b["provider"]
                else (1 if a["provider"] > b["provider"] else 0)
            )

        sorted_models.sort(key=cmp_to_key(compare))
        return sorted_models

    def get_scope_text(self) -> str:
        """返回 scope 切换提示文本。"""
        all_text = (
            theme.fg("accent", "all")
            if self.scope == "all"
            else theme.fg("muted", "all")
        )
        scoped_text = (
            theme.fg("accent", "scoped")
            if self.scope == "scoped"
            else theme.fg("muted", "scoped")
        )
        return f"{theme.fg('muted', 'Scope: ')}{all_text}{theme.fg('muted', ' | ')}{scoped_text}"

    def get_scope_hint_text(self) -> str:
        """返回 scope 切换快捷键提示。"""
        return key_hint("tui.input.tab", "scope") + theme.fg("muted", " (all/scoped)")

    def set_scope(self, scope: ModelScope) -> None:
        """切换 all/scoped 范围并重绘。"""
        if self.scope == scope:
            return
        self.scope = scope
        self.activeModels = (
            self.scopedModelItems if self.scope == "scoped" else self.allModels
        )
        current_index = next(
            (
                i
                for i, item in enumerate(self.activeModels)
                if models_are_equal(self.current_model, item["model"])
            ),
            -1,
        )
        self.selected_index = max(current_index, 0)
        self.filter_models(self.search_input.get_value())
        if self.scopeText is not None:
            self.scopeText.set_text(self.get_scope_text())

    def filter_models(self, query: str) -> None:
        """按查询过滤当前范围的模型。"""
        self.filteredModels = (
            fuzzy_filter(
                self.activeModels,
                query,
                lambda item: get_model_selector_search_text(
                    {
                        "id": item["id"],
                        "provider": item["provider"],
                        "name": item["model"]["name"],
                    }
                ),
            )
            if query
            else self.activeModels
        )
        self.selected_index = min(
            self.selected_index, max(0, len(self.filteredModels) - 1)
        )
        self.update_list()

    def update_list(self) -> None:
        """渲染可见模型、滚动指示与空/错误状态。"""
        self.listContainer.clear()

        max_visible = 10
        start_index = max(
            0,
            min(
                self.selected_index - max_visible // 2,
                len(self.filteredModels) - max_visible,
            ),
        )
        end_index = min(start_index + max_visible, len(self.filteredModels))

        # Show visible slice of filtered models
        for i in range(start_index, end_index):
            item = self.filteredModels[i]
            if item is None:
                continue

            is_selected = i == self.selected_index
            is_current = models_are_equal(self.current_model, item["model"])

            if is_selected:
                prefix = theme.fg("accent", "→ ")
                model_text = f"{item['id']}"
                provider_badge = theme.fg("muted", f"[{item['provider']}]")
                checkmark = theme.fg("success", " ✓") if is_current else ""
                line = f"{prefix + theme.fg('accent', model_text)} {provider_badge}{checkmark}"
            else:
                model_text = f"  {item['id']}"
                provider_badge = theme.fg("muted", f"[{item['provider']}]")
                checkmark = theme.fg("success", " ✓") if is_current else ""
                line = f"{model_text} {provider_badge}{checkmark}"

            self.listContainer.add_child(Text(line, 0, 0))

        # Add scroll indicator if needed
        if start_index > 0 or end_index < len(self.filteredModels):
            scroll_info = theme.fg(
                "muted", f"  ({self.selected_index + 1}/{len(self.filteredModels)})"
            )
            self.listContainer.add_child(Text(scroll_info, 0, 0))

        # Show error message or "no results" if empty
        if self.error_message:
            # Show error in red
            error_lines = self.error_message.split("\n")
            for line in error_lines:
                self.listContainer.add_child(Text(theme.fg("error", line), 0, 0))
        elif len(self.filteredModels) == 0:
            self.listContainer.add_child(
                Text(theme.fg("muted", "  No matching models"), 0, 0)
            )
        else:
            selected = self.filteredModels[self.selected_index]
            self.listContainer.add_child(Spacer(1))
            self.listContainer.add_child(
                Text(
                    theme.fg("muted", f"  Model Name: {selected['model']['name']}"),
                    0,
                    0,
                )
            )

    def handle_input(self, key_data: str) -> None:
        """处理 scope 切换、导航、确认、取消与搜索输入。"""
        kb = get_keybindings()
        if kb.matches(key_data, "tui.input.tab"):
            if len(self.scopedModelItems) > 0:
                next_scope: ModelScope = "scoped" if self.scope == "all" else "all"
                self.set_scope(next_scope)
                if self.scopeHintText is not None:
                    self.scopeHintText.set_text(self.get_scope_hint_text())
            return
        # Up arrow - wrap to bottom when at top
        if kb.matches(key_data, "tui.select.up"):
            if len(self.filteredModels) == 0:
                return
            self.selected_index = (
                len(self.filteredModels) - 1
                if self.selected_index == 0
                else self.selected_index - 1
            )
            self.update_list()
        # Down arrow - wrap to top when at bottom
        elif kb.matches(key_data, "tui.select.down"):
            if len(self.filteredModels) == 0:
                return
            self.selected_index = (
                0
                if self.selected_index == len(self.filteredModels) - 1
                else self.selected_index + 1
            )
            self.update_list()
        # Enter
        elif kb.matches(key_data, "tui.select.confirm"):
            selected_model = (
                self.filteredModels[self.selected_index]
                if self.filteredModels
                else None
            )
            if selected_model is not None:
                self.handle_select(selected_model["model"])
        # Escape or Ctrl+C
        elif kb.matches(key_data, "tui.select.cancel"):
            self.onCancelCallback()
        # Pass everything else to search input
        else:
            self.search_input.handle_input(key_data)
            self.filter_models(self.search_input.get_value())

    def handle_select(self, model: Model) -> None:
        """保存默认模型并通知选择回调。"""
        # Save as new default
        self.settings_manager.set_default_model_and_provider(
            model["provider"], model["id"]
        )
        self.onSelectCallback(model)

    def get_search_input(self) -> Input:
        """返回搜索输入框。"""
        return self.search_input

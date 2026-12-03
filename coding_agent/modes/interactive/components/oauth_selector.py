"""认证 provider 选择器。"""

from collections.abc import Callable
from typing import Any, Literal, TypedDict

from ui.tui import (
    Container,
    Focusable,
    Input,
    Spacer,
    TruncatedText,
    fuzzy_filter,
    get_keybindings,
)

from ....core.auth_storage import AuthStatus
from ....core.model_registry import AuthStorageLike
from ..theme.theme import theme
from .dynamic_border import DynamicBorder


class AuthSelectorProvider(TypedDict):
    """选择器中的一个 provider。"""

    id: str
    name: str
    authType: Literal["oauth", "api_key"]


class OAuthSelectorComponent(Container, Focusable):
    """渲染登录/登出 provider 选择器。"""

    def __init__(
        self,
        mode: Literal["login", "logout"],
        auth_storage: AuthStorageLike,
        providers: list[AuthSelectorProvider],
        on_select: Callable[[str], Any],
        on_cancel: Callable[[], None],
        get_auth_status: Callable[[str], AuthStatus] | None = None,
    ) -> None:
        super().__init__()

        self.focused = False
        self.mode = mode
        self.auth_storage = auth_storage
        self.get_auth_status = (
            get_auth_status
            if get_auth_status is not None
            else lambda provider_id: self.auth_storage.get_auth_status(provider_id)
        )
        self.allProviders = providers
        self.filteredProviders = providers
        self.selected_index = 0
        self.onSelectCallback = on_select
        self.onCancelCallback = on_cancel

        # Add top border
        self.add_child(DynamicBorder())
        self.add_child(Spacer(1))

        # Add title
        title = (
            "Select provider to configure:"
            if mode == "login"
            else "Select provider to logout:"
        )
        self.add_child(TruncatedText(theme.fg("accent", theme.bold(title)), 1, 0))
        self.add_child(Spacer(1))

        self.search_input = Input()
        self.search_input.on_submit = self._on_search_submit  # type: ignore[reportAttributeAccessIssue]
        self.add_child(self.search_input)
        self.add_child(Spacer(1))

        # Create list container
        self.listContainer = Container()
        self.add_child(self.listContainer)

        self.add_child(Spacer(1))

        # Add bottom border
        self.add_child(DynamicBorder())

        # Initial render
        self.filter_providers("")

    def _on_search_submit(self, _value: str = "") -> None:
        """在搜索框按回车时选择当前 provider。"""
        selected_provider = (
            self.filteredProviders[self.selected_index]
            if self.selected_index < len(self.filteredProviders)
            else None
        )
        if selected_provider is not None:
            self.onSelectCallback(selected_provider["id"])

    def filter_providers(self, query: str) -> None:
        """按查询过滤 provider 并重绘列表。"""
        self.filteredProviders = (
            fuzzy_filter(
                self.allProviders,
                query,
                lambda provider: (
                    f"{provider['name']} {provider['id']} {provider['authType']}"
                ),
            )
            if query
            else self.allProviders
        )
        self.selected_index = max(
            0, min(self.selected_index, max(0, len(self.filteredProviders) - 1))
        )
        self.update_list()

    def update_list(self) -> None:
        """渲染可见 provider、滚动指示与空状态。"""
        self.listContainer.clear()

        max_visible = 8
        start_index = max(
            0,
            min(
                self.selected_index - max_visible // 2,
                len(self.filteredProviders) - max_visible,
            ),
        )
        end_index = min(start_index + max_visible, len(self.filteredProviders))

        for i in range(start_index, end_index):
            provider = self.filteredProviders[i]
            if provider is None:
                continue

            is_selected = i == self.selected_index

            status_indicator = self.format_status_indicator(provider)
            if is_selected:
                prefix = theme.fg("accent", "→ ")
                text = theme.fg("accent", provider["name"])
                line = prefix + text + status_indicator
            else:
                text = f"  {theme.fg('text', provider['name'])}"
                line = text + status_indicator

            self.listContainer.add_child(TruncatedText(line, 1, 0))

        if start_index > 0 or end_index < len(self.filteredProviders):
            scroll_info = theme.fg(
                "muted", f"  ({self.selected_index + 1}/{len(self.filteredProviders)})"
            )
            self.listContainer.add_child(TruncatedText(scroll_info, 1, 0))

        # Show "no providers" if empty
        if len(self.filteredProviders) == 0:
            if len(self.allProviders) == 0:
                message = (
                    "No providers available"
                    if self.mode == "login"
                    else "No providers logged in. Use /login first."
                )
            else:
                message = "No matching providers"
            self.listContainer.add_child(
                TruncatedText(theme.fg("muted", f"  {message}"), 1, 0)
            )

    def format_status_indicator(self, provider: AuthSelectorProvider) -> str:
        """返回 provider 的认证状态标记。"""
        credential = self.auth_storage.get(provider["id"])
        if credential is not None and credential.get("type") == provider["authType"]:
            return theme.fg("success", " ✓ configured")
        if credential is not None:
            label = (
                "subscription configured"
                if credential.get("type") == "oauth"
                else "API key configured"
            )
            return theme.fg("muted", " • ") + theme.fg("warning", label)
        if provider["authType"] != "api_key":
            return theme.fg("muted", " • unconfigured")

        status = self.get_auth_status(provider["id"])
        source = status.get("source")
        if source == "environment":
            return theme.fg("success", f" ✓ env: {status.get('label') or 'API key'}")
        if source == "runtime":
            return theme.fg("success", " ✓ runtime API key")
        if source == "fallback":
            return theme.fg("success", " ✓ custom API key")
        if source == "models_json_key":
            return theme.fg("success", " ✓ key in models.json")
        if source == "models_json_command":
            return theme.fg("success", " ✓ command in models.json")
        return theme.fg("muted", " • unconfigured")

    def handle_input(self, key_data: str) -> None:
        """处理导航、确认、取消与搜索输入。"""
        kb = get_keybindings()
        # Up arrow
        if kb.matches(key_data, "tui.select.up"):
            if len(self.filteredProviders) == 0:
                return
            self.selected_index = max(0, self.selected_index - 1)
            self.update_list()
        # Down arrow
        elif kb.matches(key_data, "tui.select.down"):
            if len(self.filteredProviders) == 0:
                return
            self.selected_index = min(
                len(self.filteredProviders) - 1, self.selected_index + 1
            )
            self.update_list()
        # Enter
        elif kb.matches(key_data, "tui.select.confirm"):
            selected_provider = (
                self.filteredProviders[self.selected_index]
                if self.selected_index < len(self.filteredProviders)
                else None
            )
            if selected_provider is not None:
                self.onSelectCallback(selected_provider["id"])
        # Escape or Ctrl+C
        elif kb.matches(key_data, "tui.select.cancel"):
            self.onCancelCallback()
        # Pass everything else to search input
        else:
            self.search_input.handle_input(key_data)
            self.filter_providers(self.search_input.get_value())

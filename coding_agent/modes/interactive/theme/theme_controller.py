"""交互模式的主题控制与终端配色同步。"""

from collections.abc import Callable
from typing import TypedDict, cast

from coding_agent.theme import (
    TerminalTheme,
    Theme,
    detect_terminal_background_from_env,
    detect_terminal_background_theme,
    detect_terminal_theme_for_auto,
    init_theme,
    parse_auto_theme_setting,
    resolve_theme_setting,
    set_theme,
    set_theme_instance,
)
from ui.tui import TUI

from ....core.settings import SettingsManager


class ThemeResult(TypedDict, total=False):
    success: bool
    error: str


class InteractiveThemeController:
    def __init__(
        self,
        ui: TUI,
        settings_manager: SettingsManager,
        show_error: Callable[[str], None],
        on_changed: Callable[[], None],
    ) -> None:
        self.ui = ui
        self.settings_manager = settings_manager
        self.show_error = show_error
        self.on_changed = on_changed
        self._state: dict[str, TerminalTheme] = {
            "terminal_theme": cast(
                TerminalTheme,
                detect_terminal_background_from_env().get("theme") or "dark",
            )
        }
        self.activeThemeName: str | None = None
        self.autoSyncEnabled = False
        self.activeThemeName = resolve_theme_setting(
            self.settings_manager.get_theme_setting(), self._state["terminal_theme"]
        )
        init_theme(self.activeThemeName, True)
        self.ui.on_terminal_color_scheme_change(
            lambda terminal_theme: self.apply_terminal_theme(terminal_theme)
        )

    async def apply_from_settings(self) -> None:
        theme_setting = self.settings_manager.get_theme_setting()
        auto_theme = parse_auto_theme_setting(theme_setting)
        if auto_theme is not None:
            self._state["terminal_theme"] = await detect_terminal_theme_for_auto(
                ui=self.ui, timeout_ms=100
            )
            self.set_auto_sync(True)
            self.apply_theme_name(
                auto_theme["lightTheme"]
                if self._state["terminal_theme"] == "light"
                else auto_theme["darkTheme"],
                True,
            )
            return

        self.set_auto_sync(False)
        if theme_setting is not None:
            self.apply_theme_name(theme_setting, True)
            return

        detection = await detect_terminal_background_theme(ui=self.ui, timeout_ms=100)
        self._state["terminal_theme"] = cast(
            TerminalTheme, detection.get("theme") or "dark"
        )
        if not self.apply_theme_name(
            cast(TerminalTheme, detection.get("theme") or "dark")
        ).get("success"):
            return
        if detection.get("confidence") == "high":
            self.settings_manager.set_theme(
                cast(TerminalTheme, detection.get("theme") or "dark")
            )
            await self.settings_manager.flush()

    def set_theme_name(self, theme_name: str, show_error: bool = False) -> ThemeResult:
        self.set_auto_sync(False)
        return self.apply_theme_name(theme_name, show_error)

    def set_theme_instance(self, theme_instance: Theme) -> ThemeResult:
        self.set_auto_sync(False)
        set_theme_instance(theme_instance)
        self.activeThemeName = "<in-memory>"
        self.notify_changed()
        return {"success": True}

    def preview(self, theme_setting_or_name: str) -> None:
        resolved = resolve_theme_setting(
            theme_setting_or_name, self._state["terminal_theme"]
        )
        theme_name = resolved if resolved is not None else self.activeThemeName
        if not theme_name:
            return
        if set_theme(theme_name, True)["success"]:
            self.ui.invalidate()
            self.ui.request_render()

    def disable_auto_sync(self) -> None:
        self.set_auto_sync(False)

    def get_terminal_theme(self) -> TerminalTheme:
        return self._state["terminal_theme"]

    def apply_theme_name(
        self, theme_name: str, show_error: bool = False
    ) -> ThemeResult:
        result = set_theme(theme_name, True)
        self.activeThemeName = theme_name if result["success"] else "dark"
        self.notify_changed()
        if not result["success"] and show_error:
            self.show_error(
                f'Failed to load theme "{theme_name}": {result.get("error")}\nFell back to dark theme.'
            )
        return cast("ThemeResult", result)

    def notify_changed(self) -> None:
        self.ui.invalidate()
        self.on_changed()

    def set_auto_sync(self, enabled: bool) -> None:
        if self.autoSyncEnabled == enabled:
            return
        self.autoSyncEnabled = enabled
        self.ui.set_terminal_color_scheme_notifications(enabled)

    def apply_terminal_theme(self, terminal_theme: TerminalTheme) -> None:
        if not self.autoSyncEnabled:
            return
        self._state["terminal_theme"] = terminal_theme
        auto_theme = parse_auto_theme_setting(self.settings_manager.get_theme_setting())
        if auto_theme is None:
            self.set_auto_sync(False)
            return
        theme_name = (
            auto_theme["lightTheme"]
            if terminal_theme == "light"
            else auto_theme["darkTheme"]
        )
        if theme_name != self.activeThemeName:
            self.apply_theme_name(theme_name)

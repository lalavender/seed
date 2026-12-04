"""首次设置对话框。"""

from collections.abc import Callable
from typing import TypedDict

from coding_agent.app_config import APP_NAME
from coding_agent.modes.interactive.theme.theme import TerminalTheme, theme
from ui.tui import Container, Spacer, Text, get_keybindings

from ..layout.dynamic_border import DynamicBorder
from ..tool_ui.keybinding_hints import key_hint, raw_key_hint


class FirstTimeSetupResult(TypedDict):
    """首次设置结果。"""

    theme: TerminalTheme
    shareAnalytics: bool


class FirstTimeSetupOptions(TypedDict):
    """首次设置对话框的输入。"""

    detected_theme: TerminalTheme
    on_theme_preview: Callable[[TerminalTheme], None]
    onSubmit: Callable[[FirstTimeSetupResult], None]
    onCancel: Callable[[], None]


class ThemeOption(TypedDict):
    """主题选项。"""

    value: TerminalTheme
    label: str


class AnalyticsOption(TypedDict):
    """遥测选项。"""

    value: bool
    label: str


THEME_OPTIONS: list[ThemeOption] = [
    {"value": "dark", "label": "Dark"},
    {"value": "light", "label": "Light"},
]

ANALYTICS_OPTIONS: list[AnalyticsOption] = [
    {"value": True, "label": "Share anonymous usage data"},
    {"value": False, "label": "Don't share"},
]

SETUP_LOGO_LINES = ["██████", "██  ██", "████  ██", "██    ██"]


class FirstTimeSetupComponent(Container):
    """首次设置对话框：选择主题与遥测开关。"""

    def __init__(self, options: FirstTimeSetupOptions) -> None:
        super().__init__()
        self.options = options
        self.step = "theme"
        self.analyticsIndex = 0
        theme_index = next(
            (
                i
                for i, option in enumerate(THEME_OPTIONS)
                if option["value"] == options["detected_theme"]
            ),
            -1,
        )
        self.theme_index = max(0, theme_index)
        self.update()

    def update(self) -> None:
        """Rebuild the whole dialog on every change so theme previews recolor all text."""
        self.clear()
        self.add_child(DynamicBorder())
        self.add_child(Spacer(1))
        self.add_child(Text(theme.fg("accent", "\n".join(SETUP_LOGO_LINES)), 1, 0))
        self.add_child(Spacer(1))
        self.add_child(
            Text(
                theme.fg(
                    "accent",
                    theme.bold(f"Welcome to {APP_NAME}, the minimal coding agent."),
                ),
                1,
                0,
            )
        )
        self.add_child(Spacer(1))

        if self.step == "theme":
            self.add_child(Text(theme.fg("text", "Pick a theme."), 1, 0))
            self.add_child(
                Text(
                    theme.fg(
                        "muted",
                        f"Detected system appearance: {self.options['detected_theme']}",
                    ),
                    1,
                    0,
                )
            )
            self.add_child(Spacer(1))
            self.add_option_list(
                [option["label"] for option in THEME_OPTIONS], self.theme_index
            )
        else:
            self.add_child(
                Text(theme.fg("text", "Opt-in to anonymous usage data sharing?"), 1, 0)
            )
            self.add_child(
                Text(
                    theme.fg(
                        "muted",
                        "Opting in stores a tracking identifier in settings.json and enables anonymous\n"
                        "usage analytics. This helps us to better debug, reproduce, and resolve issues\n"
                        "and bugs within Seed. You can observe what is shared using /privacy and make\n"
                        "changes anytime in settings.json.",
                    ),
                    1,
                    0,
                )
            )
            self.add_child(Spacer(1))
            self.add_option_list(
                [option["label"] for option in ANALYTICS_OPTIONS], self.analyticsIndex
            )

        self.add_child(Spacer(1))
        self.add_child(
            Text(
                raw_key_hint("↑↓", "navigate")
                + "  "
                + key_hint(
                    "tui.select.confirm",
                    "continue" if self.step == "theme" else "finish",
                )
                + "  "
                + key_hint("tui.select.cancel", "skip setup"),
                1,
                0,
            )
        )
        self.add_child(Spacer(1))
        self.add_child(DynamicBorder())

    def add_option_list(self, labels: list[str], selected_index: int) -> None:
        """添加带选中标记的选项列表。"""
        for i in range(len(labels)):
            is_selected = i == selected_index
            prefix = theme.fg("accent", "→ ") if is_selected else "  "
            label = (
                theme.fg("accent", labels[i])
                if is_selected
                else theme.fg("text", labels[i])
            )
            self.add_child(Text(f"{prefix}{label}", 1, 0))

    def move_selection(self, delta: int) -> None:
        """移动选中项，并在主题步骤触发预览。"""
        if self.step == "theme":
            next_ = max(0, min(len(THEME_OPTIONS) - 1, self.theme_index + delta))
            if next_ != self.theme_index:
                self.theme_index = next_
                self.options["on_theme_preview"](
                    THEME_OPTIONS[self.theme_index]["value"]
                )
        else:
            self.analyticsIndex = max(
                0, min(len(ANALYTICS_OPTIONS) - 1, self.analyticsIndex + delta)
            )
        self.update()

    def handle_input(self, key_data: str) -> None:
        """处理导航、确认和取消按键。"""
        kb = get_keybindings()
        if kb.matches(key_data, "tui.select.up") or key_data == "k":
            self.move_selection(-1)
        elif kb.matches(key_data, "tui.select.down") or key_data == "j":
            self.move_selection(1)
        elif kb.matches(key_data, "tui.select.confirm") or key_data == "\n":
            if self.step == "theme":
                self.step = "analytics"
                self.update()
            else:
                self.options["onSubmit"](
                    FirstTimeSetupResult(
                        theme=THEME_OPTIONS[self.theme_index]["value"],
                        shareAnalytics=ANALYTICS_OPTIONS[self.analyticsIndex]["value"],
                    )
                )
        elif kb.matches(key_data, "tui.select.cancel"):
            self.options["onCancel"]()

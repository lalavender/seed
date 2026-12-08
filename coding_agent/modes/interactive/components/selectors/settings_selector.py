"""设置选择器组件。"""

from collections.abc import Callable
from typing import Any, Literal, NotRequired, TypedDict, cast

from agent import ThinkingLevel
from ai import Transport
from coding_agent.keybinding_hints import key_display_text
from coding_agent.theme import (
    TerminalTheme,
    get_select_list_theme,
    get_settings_list_theme,
    parse_auto_theme_setting,
    theme,
)
from ui.tui import (
    Component,
    Container,
    SelectItem,
    SelectList,
    SelectListLayoutOptions,
    SettingItem,
    SettingsList,
    SettingsListOptions,
    Spacer,
    Text,
    get_capabilities,
)

from .....core.settings import (
    HTTP_IDLE_TIMEOUT_CHOICES,
    DefaultProjectTrust,
    WarningSettings,
    format_http_idle_timeout_ms,
)
from ..layout.dynamic_border import DynamicBorder

SteeringMode = Literal["all", "one-at-a-time"]
DoubleEscapeAction = Literal["fork", "tree", "none"]
TreeFilterMode = Literal["default", "no-tools", "user-only", "labeled-only", "all"]
SingleOrAutomaticMode = Literal["single", "automatic"]

SETTINGS_SUBMENU_SELECT_LIST_LAYOUT = SelectListLayoutOptions(
    min_primary_column_width=12,
    max_primary_column_width=32,
)

THINKING_DESCRIPTIONS: dict[ThinkingLevel, str] = {
    "off": "No reasoning",
    "minimal": "Very brief reasoning (~1k tokens)",
    "low": "Light reasoning (~2k tokens)",
    "medium": "Moderate reasoning (~8k tokens)",
    "high": "Deep reasoning (~16k tokens)",
    "xhigh": "Extra-high reasoning (~32k tokens)",
    "max": "Maximum reasoning (~64k tokens)",
}

DEFAULT_PROJECT_TRUST_LABELS: dict[DefaultProjectTrust, str] = {
    "ask": "Ask",
    "always": "Always trust",
    "never": "Never trust",
}

DEFAULT_PROJECT_TRUST_BY_LABEL: dict[str, DefaultProjectTrust] = {
    label: value for value, label in DEFAULT_PROJECT_TRUST_LABELS.items()
}


class SettingsConfig(TypedDict, total=False):
    autoCompact: bool
    showImages: bool
    imageWidthCells: int
    autoResizeImages: bool
    blockImages: bool
    enableSkillCommands: bool
    steeringMode: SteeringMode
    followUpMode: SteeringMode
    transport: Transport
    httpIdleTimeoutMs: int
    thinkingLevel: ThinkingLevel
    availableThinkingLevels: list[ThinkingLevel]
    currentTheme: str
    terminalTheme: TerminalTheme
    availableThemes: list[str]
    hideThinkingBlock: bool
    collapseChangelog: bool
    enableInstallTelemetry: bool
    doubleEscapeAction: DoubleEscapeAction
    treeFilterMode: TreeFilterMode
    showHardwareCursor: bool
    editorPaddingX: int
    outputPad: int
    autocompleteMaxVisible: int
    quietStartup: bool
    sessionShareDestination: Literal["auto", "gist", "radius"]
    defaultProjectTrust: DefaultProjectTrust
    clearOnShrink: bool
    showTerminalProgress: bool
    warnings: WarningSettings


class SettingsCallbacks(TypedDict, total=False):
    onAutoCompactChange: Callable[[bool], Any]
    onShowImagesChange: Callable[[bool], Any]
    onImageWidthCellsChange: Callable[[int], Any]
    onAutoResizeImagesChange: Callable[[bool], Any]
    onBlockImagesChange: Callable[[bool], Any]
    onEnableSkillCommandsChange: Callable[[bool], Any]
    onSteeringModeChange: Callable[[SteeringMode], Any]
    onFollowUpModeChange: Callable[[SteeringMode], Any]
    onTransportChange: Callable[[Transport], Any]
    onHttpIdleTimeoutMsChange: Callable[[int], Any]
    onThinkingLevelChange: Callable[[ThinkingLevel], Any]
    onThemeChange: Callable[[str], Any]
    on_theme_preview: NotRequired[Callable[[str], Any]]
    onHideThinkingBlockChange: Callable[[bool], Any]
    onCollapseChangelogChange: Callable[[bool], Any]
    onEnableInstallTelemetryChange: Callable[[bool], Any]
    onDoubleEscapeActionChange: Callable[[DoubleEscapeAction], Any]
    onTreeFilterModeChange: Callable[[TreeFilterMode], Any]
    onShowHardwareCursorChange: Callable[[bool], Any]
    onEditorPaddingXChange: Callable[[int], Any]
    onOutputPadChange: Callable[[int], Any]
    onAutocompleteMaxVisibleChange: Callable[[int], Any]
    onQuietStartupChange: Callable[[bool], Any]
    onSessionShareDestinationChange: Callable[[Literal["auto", "gist", "radius"]], Any]
    onDefaultProjectTrustChange: Callable[[DefaultProjectTrust], Any]
    onClearOnShrinkChange: Callable[[bool], Any]
    onShowTerminalProgressChange: Callable[[bool], Any]
    onWarningsChange: Callable[[WarningSettings], Any]
    onCancel: Callable[[], Any]


class WarningSettingsSubmenu(Container):
    """A submenu component for selecting from a list of options."""

    def __init__(
        self,
        warnings: WarningSettings,
        on_change: Callable[[WarningSettings], None],
        on_cancel: Callable[[], None],
    ) -> None:
        super().__init__()

        self.state: WarningSettings = cast("WarningSettings", dict(warnings))

        items: list[SettingItem] = [
            SettingItem(
                id="anthropic-extra-usage",
                label="Anthropic extra usage",
                description="Warn when Anthropic subscription auth may use paid extra usage",
                current_value="true"
                if self.state.get("anthropicExtraUsage", True)
                else "false",
                values=["true", "false"],
            ),
        ]

        def change(id: str, new_value: str) -> None:
            if id == "anthropic-extra-usage":
                self.state = cast("WarningSettings", dict(self.state))
                self.state["anthropicExtraUsage"] = new_value == "true"
                on_change(cast("WarningSettings", dict(self.state)))

        self.settings_list = SettingsList(
            items,
            min(len(items), 10),
            get_settings_list_theme(),
            change,
            on_cancel,
        )

        self.add_child(self.settings_list)

    def handle_input(self, data: str) -> None:
        self.settings_list.handle_input(data)


class SelectSubmenu(Container):
    def __init__(
        self,
        title: str,
        description: str,
        options: list[SelectItem],
        current_value: str,
        on_select: Callable[[str], None],
        on_cancel: Callable[[], None],
        on_selection_change: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__()

        # Title
        self.add_child(Text(theme.bold(theme.fg("accent", title)), 0, 0))

        # Description
        if description:
            self.add_child(Spacer(1))
            self.add_child(Text(theme.fg("muted", description), 0, 0))

        # Spacer
        self.add_child(Spacer(1))

        # Select list
        self.select_list = SelectList(
            options,
            min(len(options), 10),
            get_select_list_theme(),
            SETTINGS_SUBMENU_SELECT_LIST_LAYOUT,
        )

        # Pre-select current value
        current_index = next(
            (i for i, option in enumerate(options) if option.value == current_value), -1
        )
        if current_index != -1:
            self.select_list.set_selected_index(current_index)

        def select(item: SelectItem) -> None:
            on_select(item.value)

        self.select_list.set_on_select(select)
        self.select_list.set_on_cancel(on_cancel)

        if on_selection_change is not None:

            def selection_change(item: SelectItem) -> None:
                on_selection_change(item.value)

            self.select_list.set_on_selection_change(selection_change)

        self.add_child(self.select_list)

        # Hint
        self.add_child(Spacer(1))
        self.add_child(
            Text(theme.fg("dim", "  Enter to select · Esc to go back"), 0, 0)
        )

    def handle_input(self, data: str) -> None:
        self.select_list.handle_input(data)


def theme_items(available_themes: list[str]) -> list[SelectItem]:
    return [SelectItem(value=name, label=name) for name in available_themes]


AUTOMATIC_THEME_VALUE = "/"


def single_mode_theme_items(available_themes: list[str]) -> list[SelectItem]:
    return [
        SelectItem(
            value=AUTOMATIC_THEME_VALUE,
            label="Automatic",
            description="Use separate themes for light and dark terminal appearance",
        ),
        *theme_items(available_themes),
    ]


def preferred_theme(
    available_themes: list[str], preferred: str | None, fallback: str
) -> str:
    if preferred and preferred in available_themes:
        return preferred
    if fallback in available_themes:
        return fallback
    return available_themes[0] if available_themes else fallback


def default_automatic_themes(
    current_theme_setting: str, available_themes: list[str]
) -> dict[str, str]:
    auto_theme = parse_auto_theme_setting(current_theme_setting)
    if auto_theme:
        return {
            "lightTheme": auto_theme["lightTheme"],
            "darkTheme": auto_theme["darkTheme"],
        }

    current_fixed_theme = (
        None if "/" in current_theme_setting else current_theme_setting
    )
    theme_name = preferred_theme(available_themes, current_fixed_theme, "dark")
    return {"lightTheme": theme_name, "darkTheme": theme_name}


class ThemeSubmenu(Container):
    def __init__(
        self,
        current_theme_setting: str,
        terminal_theme: TerminalTheme,
        available_themes: list[str],
        callbacks: SettingsCallbacks,
        on_done: Callable[[str | None], None],
    ) -> None:
        super().__init__()
        self.callbacks = callbacks
        self.available_themes = available_themes
        self.terminal_theme = terminal_theme
        self.on_done = on_done
        self.originalThemeSetting = current_theme_setting
        self.input_component: Component | None = None
        auto_theme = parse_auto_theme_setting(current_theme_setting)
        automatic_themes = default_automatic_themes(
            current_theme_setting, available_themes
        )
        fixed_theme = (
            None
            if auto_theme or "/" in current_theme_setting
            else current_theme_setting
        )
        self.mode: SingleOrAutomaticMode = "automatic" if auto_theme else "single"
        self.lightTheme = automatic_themes["lightTheme"]
        self.darkTheme = automatic_themes["darkTheme"]
        self.singleTheme = preferred_theme(
            available_themes,
            fixed_theme
            if fixed_theme is not None
            else (self.get_active_automatic_theme() if auto_theme else None),
            "dark",
        )

        if self.mode == "automatic":
            self.show_automatic_menu()
        else:
            self.show_single_menu()

    def handle_input(self, data: str) -> None:
        if self.input_component is not None:
            handler = getattr(self.input_component, "handle_input", None)
            if callable(handler):
                handler(data)

    def set_content(
        self, render_component: Component, input_component: Component | None = None
    ) -> None:
        self.clear()
        self.add_child(render_component)
        self.input_component = (
            input_component if input_component is not None else render_component
        )

    def show_single_menu(self) -> None:
        self.mode = "single"

        def select(value: str) -> None:
            if value == AUTOMATIC_THEME_VALUE:
                self.mode = "automatic"
                preview = self.callbacks.get("on_theme_preview")
                if preview is not None:
                    preview(self.get_theme_setting())
                self.show_automatic_menu()
                return

            self.singleTheme = value
            self.apply(value)

        def cancel() -> None:
            self.cancel()

        def preview(value: str) -> None:
            callback = self.callbacks.get("on_theme_preview")
            if callback is not None:
                callback(
                    self.get_automatic_theme_setting()
                    if value == AUTOMATIC_THEME_VALUE
                    else value
                )

        menu = SelectSubmenu(
            "Theme",
            "Select a theme, or choose Automatic to follow terminal appearance.",
            single_mode_theme_items(self.available_themes),
            self.singleTheme,
            select,
            cancel,
            preview,
        )
        self.set_content(menu)

    def _preview_theme(self) -> None:
        callback = self.callbacks.get("on_theme_preview")
        if callback is not None:
            callback(self.get_theme_setting())

    def show_automatic_menu(self) -> None:
        self.mode = "automatic"
        content = Container()
        content.add_child(Text(theme.bold(theme.fg("accent", "Automatic Theme")), 0, 0))
        content.add_child(Spacer(1))
        content.add_child(
            Text(
                theme.fg(
                    "muted", "Choose themes for terminal light and dark appearance."
                ),
                0,
                0,
            )
        )
        content.add_child(
            Text(
                theme.fg("muted", "Light/dark detection requires terminal support."),
                0,
                0,
            )
        )
        content.add_child(Spacer(1))

        def select_light_theme(value: str, done: Callable[[str | None], None]) -> None:
            self.lightTheme = value
            self._preview_theme()
            done(value)

        def select_dark_theme(value: str, done: Callable[[str | None], None]) -> None:
            self.darkTheme = value
            self._preview_theme()
            done(value)

        light: SettingItem = SettingItem(
            id="light-theme",
            label="Light theme",
            description="Theme to use in automatic mode when the terminal is light",
            current_value=self.lightTheme,
            submenu=lambda current_value, done: self.create_theme_select(
                "Light Theme",
                "Select the theme to use for light terminal appearance",
                current_value,
                done,
                lambda value: select_light_theme(value, done),
            ),
        )
        dark: SettingItem = SettingItem(
            id="dark-theme",
            label="Dark theme",
            description="Theme to use in automatic mode when the terminal is dark",
            current_value=self.darkTheme,
            submenu=lambda current_value, done: self.create_theme_select(
                "Dark Theme",
                "Select the theme to use for dark terminal appearance",
                current_value,
                done,
                lambda value: select_dark_theme(value, done),
            ),
        )

        items: list[SettingItem] = [
            light,
            dark,
            SettingItem(
                id="apply",
                label="Apply",
                description="Save and go back",
                current_value="save and go back",
                values=["save and go back"],
            ),
            SettingItem(
                id="single-mode",
                label="Change mode",
                description="Switch to one theme for light and dark",
                current_value="switch to single theme",
                values=["switch to single theme"],
            ),
        ]

        def change(id: str, _new_value: str) -> None:
            if id == "single-mode":
                self.mode = "single"
                self.singleTheme = self.get_active_automatic_theme()
                callback = self.callbacks.get("on_theme_preview")
                if callback is not None:
                    callback(self.singleTheme)
                self.show_single_menu()
            elif id == "apply":
                self.apply(self.get_automatic_theme_setting())

        def cancel() -> None:
            self.cancel()

        settings_list = SettingsList(
            items,
            min(len(items), 10),
            get_settings_list_theme(),
            change,
            cancel,
        )
        content.add_child(settings_list)
        self.set_content(content, settings_list)

    def create_theme_select(
        self,
        title: str,
        description: str,
        current_value: str,
        done: Callable[[str | None], None],
        on_select: Callable[[str], None],
    ) -> SelectSubmenu:
        def cancel() -> None:
            callback = self.callbacks.get("on_theme_preview")
            if callback is not None:
                callback(self.get_theme_setting())
            done(None)

        def preview(value: str) -> None:
            callback = self.callbacks.get("on_theme_preview")
            if callback is not None:
                callback(value)

        return SelectSubmenu(
            title,
            description,
            theme_items(self.available_themes),
            current_value,
            on_select,
            cancel,
            preview,
        )

    def get_theme_setting(self) -> str:
        return (
            self.get_automatic_theme_setting()
            if self.mode == "automatic"
            else self.singleTheme
        )

    def get_active_automatic_theme(self) -> str:
        return self.lightTheme if self.terminal_theme == "light" else self.darkTheme

    def get_automatic_theme_setting(self) -> str:
        return f"{self.lightTheme}/{self.darkTheme}"

    def apply(self, theme_setting: str) -> None:
        self.on_done(theme_setting)

    def cancel(self) -> None:
        callback = self.callbacks.get("on_theme_preview")
        if callback is not None:
            callback(self.originalThemeSetting)
        self.on_done(None)


class SettingsSelectorComponent(Container):
    """Main settings selector component."""

    def __init__(self, config: SettingsConfig, callbacks: SettingsCallbacks) -> None:
        super().__init__()

        supports_images = bool(get_capabilities().images)
        follow_up_key = key_display_text("app.message.followUp")
        current_warnings: WarningSettings = cast(
            "WarningSettings", dict(config.get("warnings") or {})
        )

        def _on_thinking_level(value: str, done: Callable[[str | None], None]) -> None:
            callbacks["onThinkingLevelChange"](cast("Any", value))
            done(value)

        items: list[SettingItem] = [
            SettingItem(
                id="autocompact",
                label="Auto-compact",
                description="Automatically compact context when it gets too large",
                current_value="true" if config["autoCompact"] else "false",
                values=["true", "false"],
            ),
            SettingItem(
                id="steering-mode",
                label="Steering mode",
                description=(
                    "Enter while streaming queues steering messages. 'one-at-a-time': deliver one, wait for response. 'all': deliver all at once."
                ),
                current_value=config["steeringMode"],
                values=["one-at-a-time", "all"],
            ),
            SettingItem(
                id="follow-up-mode",
                label="Follow-up mode",
                description=(
                    f"{follow_up_key} queues follow-up messages until agent stops. 'one-at-a-time': deliver one, wait for response. 'all': deliver all at once."
                ),
                current_value=config["followUpMode"],
                values=["one-at-a-time", "all"],
            ),
            SettingItem(
                id="transport",
                label="Transport",
                description="Preferred transport for providers that support multiple transports",
                current_value=config["transport"],
                values=["sse", "websocket", "websocket-cached", "auto"],
            ),
            SettingItem(
                id="http-idle-timeout",
                label="HTTP idle timeout",
                description=(
                    "Maximum idle gap while waiting for HTTP headers or body chunks. Disable for local models that pause longer than five minutes."
                ),
                current_value=format_http_idle_timeout_ms(
                    config.get("httpIdleTimeoutMs", 0)
                ),
                values=[choice["label"] for choice in HTTP_IDLE_TIMEOUT_CHOICES],
            ),
            SettingItem(
                id="hide-thinking",
                label="Hide thinking",
                description="Hide thinking blocks in assistant responses",
                current_value="true" if config["hideThinkingBlock"] else "false",
                values=["true", "false"],
            ),
            SettingItem(
                id="collapse-changelog",
                label="Collapse changelog",
                description="Show condensed changelog after updates",
                current_value="true" if config["collapseChangelog"] else "false",
                values=["true", "false"],
            ),
            SettingItem(
                id="quiet-startup",
                label="Quiet startup",
                description="Disable verbose printing at startup",
                current_value="true" if config["quietStartup"] else "false",
                values=["true", "false"],
            ),
            SettingItem(
                id="share-destination",
                label="Share destination",
                description="Where /share uploads the session",
                current_value=config["sessionShareDestination"],
                values=["auto", "gist", "radius"],
            ),
            SettingItem(
                id="output-pad",
                label="Output padding",
                description="Horizontal padding around transcript messages",
                current_value=str(config.get("outputPad", 1)),
                values=["0", "1", "2"],
            ),
            SettingItem(
                id="install-telemetry",
                label="Install telemetry",
                description="Send an anonymous version/update ping after changelog-detected updates",
                current_value="true" if config["enableInstallTelemetry"] else "false",
                values=["true", "false"],
            ),
            SettingItem(
                id="default-project-trust",
                label="Default project trust",
                description="Fallback behavior when no extension or saved trust decision decides project trust",
                current_value=DEFAULT_PROJECT_TRUST_LABELS[
                    config["defaultProjectTrust"]
                ],
                values=list(DEFAULT_PROJECT_TRUST_LABELS.values()),
            ),
            SettingItem(
                id="double-escape-action",
                label="Double-escape action",
                description="Action when pressing Escape twice with empty editor",
                current_value=config["doubleEscapeAction"],
                values=["tree", "fork", "none"],
            ),
            SettingItem(
                id="tree-filter-mode",
                label="Tree filter mode",
                description="Default filter when opening /tree",
                current_value=config["treeFilterMode"],
                values=["default", "no-tools", "user-only", "labeled-only", "all"],
            ),
            SettingItem(
                id="warnings",
                label="Warnings",
                description="Enable or disable individual warnings",
                current_value="configure",
                submenu=lambda _current_value, done: WarningSettingsSubmenu(
                    current_warnings,
                    lambda warnings: _set_warnings(warnings),
                    lambda: done(None),
                ),
            ),
            SettingItem(
                id="thinking",
                label="Thinking level",
                description="Reasoning depth for thinking-capable models",
                current_value=config["thinkingLevel"],
                submenu=lambda current_value, done: SelectSubmenu(
                    "Thinking Level",
                    "Select reasoning depth for thinking-capable models",
                    [
                        SelectItem(
                            value=level,
                            label=level,
                            description=THINKING_DESCRIPTIONS[level],
                        )
                        for level in config["availableThinkingLevels"]
                    ],
                    current_value,
                    lambda value: _on_thinking_level(value, done),
                    lambda: done(None),
                ),
            ),
            SettingItem(
                id="theme",
                label="Theme",
                description="Color theme for the interface",
                current_value=config["currentTheme"],
                submenu=lambda current_value, done: ThemeSubmenu(
                    current_value,
                    config["terminalTheme"],
                    config["availableThemes"],
                    callbacks,
                    done,
                ),
            ),
        ]

        def _set_warnings(warnings: WarningSettings) -> None:
            nonlocal current_warnings
            current_warnings = warnings
            callbacks["onWarningsChange"](warnings)

        # Only show image toggle if terminal supports it
        if supports_images:
            # Insert after autocompact
            items.insert(
                1,
                SettingItem(
                    id="show-images",
                    label="Show images",
                    description="Render images inline in terminal",
                    current_value="true" if config["showImages"] else "false",
                    values=["true", "false"],
                ),
            )
            items.insert(
                2,
                SettingItem(
                    id="image-width-cells",
                    label="Image width",
                    description="Preferred inline image width in terminal cells",
                    current_value=str(config["imageWidthCells"]),
                    values=["60", "80", "120"],
                ),
            )

        # Image auto-resize toggle (always available, affects both attached and read images)
        items.insert(
            3 if supports_images else 1,
            SettingItem(
                id="auto-resize-images",
                label="Auto-resize images",
                description="Resize large images to 2000x2000 max for better model compatibility",
                current_value="true" if config["autoResizeImages"] else "false",
                values=["true", "false"],
            ),
        )

        # Block images toggle (always available, insert after auto-resize-images)
        auto_resize_index = next(
            i for i, item in enumerate(items) if item.id == "auto-resize-images"
        )
        items.insert(
            auto_resize_index + 1,
            SettingItem(
                id="block-images",
                label="Block images",
                description="Prevent images from being sent to LLM providers",
                current_value="true" if config["blockImages"] else "false",
                values=["true", "false"],
            ),
        )

        # Skill commands toggle (insert after block-images)
        block_images_index = next(
            i for i, item in enumerate(items) if item.id == "block-images"
        )
        items.insert(
            block_images_index + 1,
            SettingItem(
                id="skill-commands",
                label="Skill commands",
                description="Register skills as /skill:name commands",
                current_value="true" if config["enableSkillCommands"] else "false",
                values=["true", "false"],
            ),
        )

        # Hardware cursor toggle (insert after skill-commands)
        skill_commands_index = next(
            i for i, item in enumerate(items) if item.id == "skill-commands"
        )
        items.insert(
            skill_commands_index + 1,
            SettingItem(
                id="show-hardware-cursor",
                label="Show hardware cursor",
                description="Show the terminal cursor while still positioning it for IME support",
                current_value="true" if config["showHardwareCursor"] else "false",
                values=["true", "false"],
            ),
        )

        # Editor padding toggle (insert after show-hardware-cursor)
        hardware_cursor_index = next(
            i for i, item in enumerate(items) if item.id == "show-hardware-cursor"
        )
        items.insert(
            hardware_cursor_index + 1,
            SettingItem(
                id="editor-padding",
                label="Editor padding",
                description="Horizontal padding for input editor (0-3)",
                current_value=str(config["editorPaddingX"]),
                values=["0", "1", "2", "3"],
            ),
        )

        # Autocomplete max visible toggle (insert after editor-padding)
        editor_padding_index = next(
            i for i, item in enumerate(items) if item.id == "editor-padding"
        )
        items.insert(
            editor_padding_index + 1,
            SettingItem(
                id="autocomplete-max-visible",
                label="Autocomplete max items",
                description="Max visible items in autocomplete dropdown (3-20)",
                current_value=str(config["autocompleteMaxVisible"]),
                values=["3", "5", "7", "10", "15", "20"],
            ),
        )

        # Clear on shrink toggle (insert after autocomplete-max-visible)
        autocomplete_index = next(
            i for i, item in enumerate(items) if item.id == "autocomplete-max-visible"
        )
        items.insert(
            autocomplete_index + 1,
            SettingItem(
                id="clear-on-shrink",
                label="Clear on shrink",
                description="Clear empty rows when content shrinks (may cause flicker)",
                current_value="true" if config["clearOnShrink"] else "false",
                values=["true", "false"],
            ),
        )

        # Terminal progress toggle (insert after clear-on-shrink)
        clear_on_shrink_index = next(
            i for i, item in enumerate(items) if item.id == "clear-on-shrink"
        )
        items.insert(
            clear_on_shrink_index + 1,
            SettingItem(
                id="terminal-progress",
                label="Terminal progress",
                description="Show OSC 9;4 progress indicators in the terminal tab bar",
                current_value="true" if config["showTerminalProgress"] else "false",
                values=["true", "false"],
            ),
        )

        # Add borders
        self.add_child(DynamicBorder())

        def change(id: str, new_value: str) -> None:
            if id == "autocompact":
                callbacks["onAutoCompactChange"](new_value == "true")
            elif id == "show-images":
                callbacks["onShowImagesChange"](new_value == "true")
            elif id == "image-width-cells":
                callbacks["onImageWidthCellsChange"](int(new_value))
            elif id == "auto-resize-images":
                callbacks["onAutoResizeImagesChange"](new_value == "true")
            elif id == "block-images":
                callbacks["onBlockImagesChange"](new_value == "true")
            elif id == "skill-commands":
                callbacks["onEnableSkillCommandsChange"](new_value == "true")
            elif id == "steering-mode":
                callbacks["onSteeringModeChange"](cast("SteeringMode", new_value))
            elif id == "follow-up-mode":
                callbacks["onFollowUpModeChange"](cast("SteeringMode", new_value))
            elif id == "transport":
                callbacks["onTransportChange"](cast("Transport", new_value))
            elif id == "http-idle-timeout":
                choice = next(
                    (
                        item
                        for item in HTTP_IDLE_TIMEOUT_CHOICES
                        if item["label"] == new_value
                    ),
                    None,
                )
                if choice is not None:
                    callbacks["onHttpIdleTimeoutMsChange"](choice["timeoutMs"])
            elif id == "hide-thinking":
                callbacks["onHideThinkingBlockChange"](new_value == "true")
            elif id == "collapse-changelog":
                callbacks["onCollapseChangelogChange"](new_value == "true")
            elif id == "quiet-startup":
                callbacks["onQuietStartupChange"](new_value == "true")
            elif id == "share-destination":
                callbacks["onSessionShareDestinationChange"](
                    cast('Literal["auto", "gist", "radius"]', new_value)
                )
            elif id == "output-pad":
                callbacks["onOutputPadChange"](int(new_value))
            elif id == "install-telemetry":
                callbacks["onEnableInstallTelemetryChange"](new_value == "true")
            elif id == "default-project-trust":
                default_project_trust = DEFAULT_PROJECT_TRUST_BY_LABEL.get(new_value)
                if default_project_trust is not None:
                    callbacks["onDefaultProjectTrustChange"](default_project_trust)
            elif id == "double-escape-action":
                callbacks["onDoubleEscapeActionChange"](
                    cast("DoubleEscapeAction", new_value)
                )
            elif id == "tree-filter-mode":
                callbacks["onTreeFilterModeChange"](cast("TreeFilterMode", new_value))
            elif id == "show-hardware-cursor":
                callbacks["onShowHardwareCursorChange"](new_value == "true")
            elif id == "editor-padding":
                callbacks["onEditorPaddingXChange"](int(new_value))
            elif id == "autocomplete-max-visible":
                callbacks["onAutocompleteMaxVisibleChange"](int(new_value))
            elif id == "clear-on-shrink":
                callbacks["onClearOnShrinkChange"](new_value == "true")
            elif id == "terminal-progress":
                callbacks["onShowTerminalProgressChange"](new_value == "true")
            elif id == "theme":
                callbacks["onThemeChange"](new_value)

        self.settings_list = SettingsList(
            items,
            10,
            get_settings_list_theme(),
            change,
            callbacks["onCancel"],
            SettingsListOptions(enable_search=True),
        )

        self.add_child(self.settings_list)
        self.add_child(DynamicBorder())

    def get_settings_list(self) -> SettingsList:
        return self.settings_list

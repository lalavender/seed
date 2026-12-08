"""Extension UI context implementation."""

from collections.abc import Callable
from typing import Any, cast

from coding_agent.core.extensions import (
    AutocompleteProviderFactory,
    EditorFactory,
    ExtensionUIDialogOptions,
    ExtensionWidgetOptions,
)
from coding_agent.theme import (
    Theme,
    get_available_themes_with_paths,
    get_theme_by_name,
    theme,
)
from coding_agent.utils.text import BRACKETED_PASTE_END, BRACKETED_PASTE_START
from ui.tui import LoaderIndicatorOptions

from .program_status import report_program_status


class ExtensionUIContextImpl:
    """``ExtensionUIContext`` backed by the interactive TUI.

    Mirrors the object literal in ``createExtensionUIContext``; protocol methods
    keep their camelCase names.
    """

    def __init__(self, mode: Any) -> None:
        """绑定所属的交互模式实例。"""
        self._mode = mode

    async def select(
        self,
        title: str,
        options: list[str],
        opts: ExtensionUIDialogOptions | None = None,
    ) -> str | None:
        report_program_status("blocked", title.splitlines()[0])
        try:
            return await self._mode.show_extension_selector(title, options, opts)
        finally:
            report_program_status(
                "working" if self._mode.session.isStreaming else "idle"
            )

    async def confirm(
        self, title: str, message: str, opts: ExtensionUIDialogOptions | None = None
    ) -> bool:
        report_program_status("blocked", title.splitlines()[0])
        try:
            return await self._mode.show_extension_confirm(title, message, opts)
        finally:
            report_program_status(
                "working" if self._mode.session.isStreaming else "idle"
            )

    async def input(
        self,
        title: str,
        placeholder: str | None = None,
        opts: ExtensionUIDialogOptions | None = None,
    ) -> str | None:
        report_program_status("blocked", title.splitlines()[0])
        try:
            return await self._mode.show_extension_input(title, placeholder, opts)
        finally:
            report_program_status(
                "working" if self._mode.session.isStreaming else "idle"
            )

    def notify(self, message: str, type: str | None = None) -> None:
        self._mode.show_extension_notify(message, type)

    def emitCustomEvent(  # noqa: N802 - ExtensionUIContext 协议方法
        self, custom_type: str, payload: dict[str, Any]
    ) -> None:
        """接收扩展的自定义事件；TUI 当前不展示，事件在此丢弃。"""

    def onTerminalInput(self, handler: Callable[[str], Any]) -> Callable[[], None]:  # noqa: N802 - ExtensionUIContext 协议方法
        return self._mode.add_extension_terminal_input_listener(handler)

    def setStatus(self, key: str, text: str | None) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.set_extension_status(key, text)

    def setWorkingMessage(self, message: str | None = None) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.working_message = message
        if self._mode.loading_animation:
            self._mode.loading_animation.set_message(
                message if message is not None else self._mode.default_working_message
            )

    def setWorkingVisible(self, visible: bool) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.set_working_visible(visible)

    def setWorkingIndicator(  # noqa: N802 - ExtensionUIContext 协议方法
        self, options: LoaderIndicatorOptions | None = None
    ) -> None:
        self._mode.set_working_indicator(options)

    def setHiddenThinkingLabel(self, label: str | None = None) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.set_hidden_thinking_label(label)

    def setWidget(  # noqa: N802 - ExtensionUIContext 协议方法
        self, key: str, content: Any, options: ExtensionWidgetOptions | None = None
    ) -> None:
        self._mode.set_extension_widget(key, content, options)

    def setFooter(self, factory: Any) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.set_extension_footer(factory)

    def setHeader(self, factory: Any) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.set_extension_header(factory)

    def set_title(self, title: str) -> None:
        self._mode.ui.set_title(title)

    async def custom(self, factory: Any, options: dict[str, Any] | None = None) -> Any:
        blocked = (options or {}).get("blocked") if isinstance(options, dict) else None
        title = blocked.get("message") if isinstance(blocked, dict) else None
        if title:
            report_program_status("blocked", str(title).splitlines()[0])
        try:
            return await self._mode.show_extension_custom(factory, options)
        finally:
            if title:
                report_program_status(
                    "working" if self._mode.session.isStreaming else "idle"
                )

    def pasteToEditor(self, text: str) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.editor.handle_input(
            f"{BRACKETED_PASTE_START}{text}{BRACKETED_PASTE_END}"
        )

    def setEditorText(self, text: str) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.editor.set_text(text)

    def getEditorText(self) -> str:  # noqa: N802 - ExtensionUIContext 协议方法
        return self._mode._get_expanded_editor_text()

    async def editor(self, title: str, prefill: str | None = None) -> str | None:
        return await self._mode.show_extension_editor(title, prefill)

    def addAutocompleteProvider(self, factory: AutocompleteProviderFactory) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.autocomplete_provider_wrappers.append(factory)
        self._mode.setup_autocomplete_provider()

    def setEditorComponent(self, factory: EditorFactory | None) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.set_custom_editor_component(factory)

    def getEditorComponent(self) -> EditorFactory | None:  # noqa: N802 - ExtensionUIContext 协议方法
        return self._mode.editor_component_factory

    @property
    def theme(self) -> Theme:
        return theme

    def getAllThemes(self) -> list[dict[str, Any]]:  # noqa: N802 - ExtensionUIContext 协议方法
        return get_available_themes_with_paths()

    def getTheme(self, name: str) -> Theme | None:  # noqa: N802 - ExtensionUIContext 协议方法
        return get_theme_by_name(name)

    def set_theme(self, theme_or_name: str | Theme) -> dict[str, Any]:
        if isinstance(theme_or_name, Theme):
            return cast(
                "dict[str, Any]",
                self._mode.theme_controller.set_theme_instance(theme_or_name),
            )
        result = self._mode.theme_controller.set_theme_name(theme_or_name)
        if (
            result.get("success")
            and self._mode.settings_manager.get_theme() != theme_or_name
        ):
            self._mode.settings_manager.set_theme(theme_or_name)
        return cast("dict[str, Any]", result)

    def getToolsExpanded(self) -> bool:  # noqa: N802 - ExtensionUIContext 协议方法
        return self._mode.tool_output_expanded

    def setToolsExpanded(self, expanded: bool) -> None:  # noqa: N802 - ExtensionUIContext 协议方法
        self._mode.set_tools_expanded(expanded)

"""支持应用级快捷键的编辑器。"""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from ui.tui import Editor, EditorOptions, EditorTheme

if TYPE_CHECKING:
    from coding_agent.core.workspace import AppKeybinding, KeybindingsManager
    from ui.tui import TUI


class CustomEditor(Editor):
    """Custom editor that handles app-level keybindings for coding-agent."""

    def __init__(
        self,
        tui: TUI,
        theme: EditorTheme,
        keybindings: KeybindingsManager,
        options: EditorOptions | None = None,
    ) -> None:
        super().__init__(tui, theme, options)
        self.keybindings = keybindings
        self._action_handlers: dict[AppKeybinding, Callable[[], None]] = {}
        self._handlers: dict[str, Callable[..., Any] | None] = {}

    @property
    def on_escape(self) -> Callable[[], None] | None:
        return self._handlers.get("escape")

    def set_on_escape(self, handler: Callable[[], None] | None) -> None:
        self._handlers["escape"] = handler

    @property
    def onCtrlD(self) -> Callable[[], None] | None:  # noqa: N802 - 自定义编辑器 duck-typed 协议属性名
        return self._handlers.get("ctrl_d")

    def set_on_ctrl_d(self, handler: Callable[[], None] | None) -> None:
        self._handlers["ctrl_d"] = handler

    @property
    def onPasteImage(self) -> Callable[[], None] | None:  # noqa: N802 - 自定义编辑器 duck-typed 协议属性名
        return self._handlers.get("paste_image")

    def set_on_paste_image(self, handler: Callable[[], None] | None) -> None:
        self._handlers["paste_image"] = handler

    @property
    def onExtensionShortcut(self) -> Callable[[str], bool] | None:  # noqa: N802 - 自定义编辑器 duck-typed 协议属性名
        return self._handlers.get("extension_shortcut")

    def set_on_extension_shortcut(self, handler: Callable[[str], bool] | None) -> None:
        self._handlers["extension_shortcut"] = handler

    def get_action_handlers(self) -> dict[AppKeybinding, Callable[[], None]]:
        return dict(self._action_handlers)

    def set_action_handler(
        self, action: AppKeybinding, handler: Callable[[], None]
    ) -> None:
        self._action_handlers[action] = handler

    def on_action(self, action: AppKeybinding, handler: Callable[[], None]) -> None:
        """注册应用动作处理器。"""
        self._action_handlers[action] = handler

    def handle_input(self, data: str) -> None:
        """优先处理扩展快捷键与应用快捷键，再交给编辑器。"""
        # 先检查扩展注册的快捷键
        extension_shortcut = self._handlers.get("extension_shortcut")
        if extension_shortcut is not None and extension_shortcut(data):
            return

        # Check for paste image keybinding
        if self.keybindings.matches(data, "app.clipboard.pasteImage"):
            paste_image = self._handlers.get("paste_image")
            if paste_image is not None:
                paste_image()
            return

        # Check app keybindings first

        # Escape/interrupt - only if autocomplete is NOT active
        if self.keybindings.matches(data, "app.interrupt"):
            if not self.is_showing_autocomplete():
                # Use dynamic onEscape if set, otherwise registered handler
                handler = self._handlers.get("escape") or self._action_handlers.get(
                    "app.interrupt"
                )
                if handler is not None:
                    handler()
                    return
            # Let parent handle escape for autocomplete cancellation
            super().handle_input(data)
            return

        # Exit (Ctrl+D) - only when editor is empty
        if self.keybindings.matches(data, "app.exit") and len(self.get_text()) == 0:
            handler = self._handlers.get("ctrl_d") or self._action_handlers.get(
                "app.exit"
            )
            if handler is not None:
                handler()
            return
        # Fall through to editor handling for delete-char-forward when not empty.

        # Check all other app actions
        for action, handler in self._action_handlers.items():
            if (
                action != "app.interrupt"
                and action != "app.exit"
                and self.keybindings.matches(data, action)
            ):
                handler()
                return

        # Pass to parent for editor handling
        super().handle_input(data)

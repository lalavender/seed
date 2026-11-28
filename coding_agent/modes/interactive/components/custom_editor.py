"""支持应用级快捷键的编辑器。"""

from collections.abc import Callable
from typing import TYPE_CHECKING

from ui.tui import Editor, EditorOptions, EditorTheme

if TYPE_CHECKING:
    from coding_agent.core.keybindings import AppKeybinding, KeybindingsManager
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
        self.actionHandlers: dict[AppKeybinding, Callable[[], None]] = {}

        # Special handlers that can be dynamically replaced
        self.on_escape: Callable[[], None] | None = None
        self.onCtrlD: Callable[[], None] | None = None
        self.onPasteImage: Callable[[], None] | None = None
        self.onExtensionShortcut: Callable[[str], bool] | None = None
        """Handler for extension-registered shortcuts. Returns true if handled."""

    def on_action(self, action: AppKeybinding, handler: Callable[[], None]) -> None:
        """注册应用动作处理器。"""
        self.actionHandlers[action] = handler

    def handle_input(self, data: str) -> None:
        """优先处理扩展快捷键与应用快捷键，再交给编辑器。"""
        # 先检查扩展注册的快捷键
        if self.onExtensionShortcut is not None and self.onExtensionShortcut(data):
            return

        # Check for paste image keybinding
        if self.keybindings.matches(data, "app.clipboard.pasteImage"):
            if self.onPasteImage is not None:
                self.onPasteImage()
            return

        # Check app keybindings first

        # Escape/interrupt - only if autocomplete is NOT active
        if self.keybindings.matches(data, "app.interrupt"):
            if not self.is_showing_autocomplete():
                # Use dynamic onEscape if set, otherwise registered handler
                handler = self.on_escape or self.actionHandlers.get("app.interrupt")
                if handler is not None:
                    handler()
                    return
            # Let parent handle escape for autocomplete cancellation
            super().handle_input(data)
            return

        # Exit (Ctrl+D) - only when editor is empty
        if self.keybindings.matches(data, "app.exit") and len(self.get_text()) == 0:
            handler = self.onCtrlD or self.actionHandlers.get("app.exit")
            if handler is not None:
                handler()
            return
        # Fall through to editor handling for delete-char-forward when not empty.

        # Check all other app actions
        for action, handler in self.actionHandlers.items():
            if (
                action != "app.interrupt"
                and action != "app.exit"
                and self.keybindings.matches(data, action)
            ):
                handler()
                return

        # Pass to parent for editor handling
        super().handle_input(data)

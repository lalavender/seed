"""扩展使用的通用字符串选择器。"""

from collections.abc import Callable
from typing import TYPE_CHECKING, NotRequired, TypedDict

from coding_agent.modes.interactive.theme.theme import theme
from ui.tui import Container, Spacer, Text, get_keybindings

from ..layout.countdown_timer import CountdownTimer
from ..layout.dynamic_border import DynamicBorder
from ..tool_ui.keybinding_hints import key_hint, raw_key_hint

if TYPE_CHECKING:
    from ui.tui import TUI


class ExtensionSelectorOptions(TypedDict):
    tui: NotRequired[TUI]
    timeout: NotRequired[int | None]
    onToggleToolsExpanded: NotRequired[Callable[[], None]]


class ExtensionSelectorComponent(Container):
    """Generic selector component for extensions.

    Displays a list of string options with keyboard navigation.
    """

    def __init__(
        self,
        title: str,
        options: list[str],
        on_select: Callable[[str], None],
        on_cancel: Callable[[], None],
        opts: ExtensionSelectorOptions | None = None,
    ) -> None:
        super().__init__()

        opts = opts or {}
        self.options = options
        self.selected_index = 0
        self.onSelectCallback = on_select
        self.onCancelCallback = on_cancel
        self.onToggleToolsExpanded: Callable[[], None] | None = opts.get(
            "onToggleToolsExpanded"
        )
        self.baseTitle = title
        self.countdown: CountdownTimer | None = None

        self.add_child(DynamicBorder())
        self.add_child(Spacer(1))

        self.titleText = Text(theme.fg("accent", theme.bold(title)), 1, 0)
        self.add_child(self.titleText)
        self.add_child(Spacer(1))

        timeout = opts.get("timeout")
        tui = opts.get("tui")
        if timeout is not None and timeout > 0 and tui is not None:
            self.countdown = CountdownTimer(
                timeout,
                tui,
                lambda s: self.titleText.set_text(
                    theme.fg("accent", theme.bold(f"{self.baseTitle} ({s}s)"))
                ),
                lambda: self.onCancelCallback(),
            )

        self.listContainer = Container()
        self.add_child(self.listContainer)
        self.add_child(Spacer(1))
        self.add_child(
            Text(
                raw_key_hint("↑↓", "navigate")
                + "  "
                + key_hint("tui.select.confirm", "select")
                + "  "
                + key_hint("tui.select.cancel", "cancel"),
                1,
                0,
            )
        )
        self.add_child(Spacer(1))
        self.add_child(DynamicBorder())

        self.update_list()

    def update_list(self) -> None:
        """按当前选中项重绘列表。"""
        self.listContainer.clear()
        for i in range(len(self.options)):
            is_selected = i == self.selected_index
            text = (
                theme.fg("accent", "→ ") + theme.fg("accent", self.options[i])
                if is_selected
                else f"  {theme.fg('text', self.options[i])}"
            )
            self.listContainer.add_child(Text(text, 1, 0))

    def handle_input(self, key_data: str) -> None:
        """处理导航、确认和取消按键。"""
        kb = get_keybindings()
        if kb.matches(key_data, "app.tools.expand"):
            if self.onToggleToolsExpanded is not None:
                self.onToggleToolsExpanded()
        elif kb.matches(key_data, "tui.select.up") or key_data == "k":
            self.selected_index = max(0, self.selected_index - 1)
            self.update_list()
        elif kb.matches(key_data, "tui.select.down") or key_data == "j":
            self.selected_index = min(len(self.options) - 1, self.selected_index + 1)
            self.update_list()
        elif kb.matches(key_data, "tui.select.confirm") or key_data == "\n":
            selected = self.options[self.selected_index] if self.options else None
            if selected:
                self.onSelectCallback(selected)
        elif kb.matches(key_data, "tui.select.cancel"):
            self.onCancelCallback()

    def dispose(self) -> None:
        """停止倒计时定时器。"""
        if self.countdown is not None:
            self.countdown.dispose()

"""扩展使用的简单文本输入组件。"""

from collections.abc import Callable
from typing import TYPE_CHECKING, NotRequired, TypedDict

from coding_agent.modes.interactive.theme.theme import theme
from ui.tui import Container, Focusable, Input, Spacer, Text, get_keybindings

from ..layout.countdown_timer import CountdownTimer
from ..layout.dynamic_border import DynamicBorder
from ..tool_ui.keybinding_hints import key_hint

if TYPE_CHECKING:
    from ui.tui import TUI


class ExtensionInputOptions(TypedDict):
    tui: NotRequired[TUI]
    timeout: NotRequired[int | None]


class ExtensionInputComponent(Container, Focusable):
    """Simple text input component for extensions."""

    def __init__(
        self,
        title: str,
        _placeholder: str | None,
        on_submit: Callable[[str], None],
        on_cancel: Callable[[], None],
        opts: ExtensionInputOptions | None = None,
    ) -> None:
        super().__init__()

        opts = opts or {}
        self.onSubmitCallback = on_submit
        self.onCancelCallback = on_cancel
        self.baseTitle = title
        self.countdown: CountdownTimer | None = None
        self._focused = False

        self.add_child(DynamicBorder())
        self.add_child(Spacer(1))

        self.titleText = Text(theme.fg("accent", title), 1, 0)
        self.add_child(self.titleText)
        self.add_child(Spacer(1))

        timeout = opts.get("timeout")
        tui = opts.get("tui")
        if timeout is not None and timeout > 0 and tui is not None:
            self.countdown = CountdownTimer(
                timeout,
                tui,
                lambda s: self.titleText.set_text(
                    theme.fg("accent", f"{self.baseTitle} ({s}s)")
                ),
                lambda: self.onCancelCallback(),
            )

        self.input = Input()
        self.add_child(self.input)
        self.add_child(Spacer(1))
        self.add_child(
            Text(
                f"{key_hint('tui.select.confirm', 'submit')}  {key_hint('tui.select.cancel', 'cancel')}",
                1,
                0,
            )
        )
        self.add_child(Spacer(1))
        self.add_child(DynamicBorder())

    @property
    def focused(self) -> bool:
        """是否获得焦点。"""
        return self._focused

    @focused.setter
    def focused(self, value: bool) -> None:
        self._focused = value
        self.input.set_focused(value)

    def handle_input(self, key_data: str) -> None:
        """处理确认、取消与普通文本输入。"""
        kb = get_keybindings()
        if kb.matches(key_data, "tui.select.confirm") or key_data == "\n":
            self.onSubmitCallback(self.input.get_value())
        elif kb.matches(key_data, "tui.select.cancel"):
            self.onCancelCallback()
        else:
            self.input.handle_input(key_data)

    def dispose(self) -> None:
        """停止倒计时定时器。"""
        if self.countdown is not None:
            self.countdown.dispose()

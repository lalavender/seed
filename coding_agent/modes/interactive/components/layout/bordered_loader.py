"""带边框的加载指示组件。"""

from collections.abc import Callable
from typing import TYPE_CHECKING, NotRequired, Protocol, TypedDict

from agent import AbortController
from coding_agent.modes.interactive.theme.theme import Theme
from ui.tui import CancellableLoader, Container, Loader, Spacer, Text

from ..tool_ui.keybinding_hints import key_hint
from .dynamic_border import DynamicBorder

if TYPE_CHECKING:
    from ui.tui import TUI


class _AbortSignal(Protocol):
    @property
    def aborted(self) -> bool: ...


class BorderedLoaderOptions(TypedDict):
    cancellable: NotRequired[bool]


class BorderedLoader(Container):
    """扩展 UI 使用的带边框加载指示。"""

    def __init__(
        self,
        tui: TUI,
        theme: Theme,
        message: str,
        options: BorderedLoaderOptions | None = None,
    ) -> None:
        super().__init__()
        options = options or {}
        self.cancellable = options.get("cancellable", True)
        self.signalController: AbortController | None = None

        def border_color(text: str) -> str:
            return theme.fg("border", text)

        self.add_child(DynamicBorder(border_color))

        if self.cancellable:
            self.loader: CancellableLoader | Loader = CancellableLoader(
                tui,
                lambda s: theme.fg("accent", s),
                lambda s: theme.fg("muted", s),
                message,
            )
        else:
            self.signalController = AbortController()
            self.loader = Loader(
                tui,
                lambda s: theme.fg("accent", s),
                lambda s: theme.fg("muted", s),
                message,
            )

        self.add_child(self.loader)
        if self.cancellable:
            self.add_child(Spacer(1))
            self.add_child(Text(key_hint("tui.select.cancel", "cancel"), 1, 0))
        self.add_child(Spacer(1))
        self.add_child(DynamicBorder(border_color))

    @property
    def signal(self) -> _AbortSignal:
        """返回取消信号。"""
        if isinstance(self.loader, CancellableLoader):
            return self.loader.signal
        if self.signalController is not None:
            return self.signalController.signal
        return AbortController().signal

    @property
    def on_abort(self) -> Callable[[], None] | None:
        """返回取消回调。"""
        return getattr(self.loader, "on_abort", None) if self.cancellable else None

    @on_abort.setter
    def on_abort(self, fn: Callable[[], None] | None) -> None:
        if isinstance(self.loader, CancellableLoader):
            self.loader.on_abort = fn

    def handle_input(self, data: str) -> None:
        """把输入转发给可取消加载器。"""
        if isinstance(self.loader, CancellableLoader):
            self.loader.handle_input(data)

    def dispose(self) -> None:
        """释放加载器资源。"""
        dispose = getattr(self.loader, "dispose", None)
        if callable(dispose):
            dispose()
        else:
            self.loader.stop()

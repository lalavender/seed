"""带边框的加载指示组件。"""

from collections.abc import Callable
from typing import TYPE_CHECKING, NotRequired, TypedDict

from agent import AbortController
from coding_agent.modes.interactive.theme.theme import Theme
from ui.tui import CancellableLoader, Container, Loader, Spacer, Text

from .dynamic_border import DynamicBorder
from .keybinding_hints import key_hint

if TYPE_CHECKING:
    from agent import AbortSignal
    from ui.tui import TUI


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
    def signal(self) -> AbortSignal:
        """返回取消信号。"""
        if self.cancellable:
            return self.loader.signal  # type: ignore[union-attr]
        if self.signalController is not None:
            return self.signalController.signal
        return AbortController().signal

    @property
    def on_abort(self) -> Callable[[], None] | None:
        """返回取消回调。"""
        return getattr(self.loader, "on_abort", None) if self.cancellable else None

    @on_abort.setter
    def on_abort(self, fn: Callable[[], None] | None) -> None:
        if self.cancellable:
            self.loader.on_abort = fn  # type: ignore[union-attr]

    def handle_input(self, data: str) -> None:
        """把输入转发给可取消加载器。"""
        if self.cancellable:
            self.loader.handle_input(data)  # type: ignore[union-attr]

    def dispose(self) -> None:
        """释放加载器资源。"""
        if callable(getattr(self.loader, "dispose", None)):
            self.loader.dispose()  # type: ignore[union-attr]
        elif callable(getattr(self.loader, "stop", None)):
            self.loader.stop()

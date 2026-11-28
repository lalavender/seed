"""Text component with an optional animated spinner."""

import threading
from collections.abc import Callable
from dataclasses import dataclass

from ..tui import TUI
from .text import Text

DEFAULT_FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
DEFAULT_INTERVAL_MS = 80


@dataclass(slots=True)
class LoaderIndicatorOptions:
    """Custom spinner frames and refresh interval."""

    frames: list[str] | None = None
    interval_ms: int | None = None


class Loader(Text):
    """Text component with an optional spinning indicator."""

    def __init__(
        self,
        ui: TUI,
        spinner_color_fn: Callable[[str], str],
        message_color_fn: Callable[[str], str],
        message: str = "Loading...",
        indicator: LoaderIndicatorOptions | None = None,
    ) -> None:
        """Create a loader bound to ``ui`` and start the spinner."""
        super().__init__("", 1, 0)
        self.ui = ui
        self.spinner_color_fn = spinner_color_fn
        self.message_color_fn = message_color_fn
        self.message = message
        self.frames = list(DEFAULT_FRAMES)
        self.interval_ms = DEFAULT_INTERVAL_MS
        self.current_frame = 0
        self.interval_id: threading.Timer | None = None
        self.render_indicator_verbatim = False
        self.set_indicator(indicator)

    def render(self, width: int) -> list[str]:
        return ["", *super().render(width)]

    def start(self) -> None:
        self.update_display()
        self.restart_animation()

    def stop(self) -> None:
        if self.interval_id is not None:
            self.interval_id.cancel()
            self.interval_id = None

    def set_message(self, message: str) -> None:
        self.message = message
        self.update_display()

    def set_indicator(self, indicator: LoaderIndicatorOptions | None) -> None:
        self.render_indicator_verbatim = indicator is not None
        self.frames = (
            list(DEFAULT_FRAMES)
            if indicator is None or indicator.frames is None
            else list(indicator.frames)
        )
        self.interval_ms = (
            indicator.interval_ms
            if indicator is not None
            and indicator.interval_ms
            and indicator.interval_ms > 0
            else DEFAULT_INTERVAL_MS
        )
        self.current_frame = 0
        self.start()

    def restart_animation(self) -> None:
        self.stop()
        if len(self.frames) <= 1:
            return

        def tick() -> None:
            self.current_frame = (self.current_frame + 1) % len(self.frames)
            self.update_display()
            if self.interval_id is not None:
                timer = threading.Timer(self.interval_ms / 1000.0, tick)
                timer.daemon = True
                self.interval_id = timer
                timer.start()

        timer = threading.Timer(self.interval_ms / 1000.0, tick)
        timer.daemon = True
        self.interval_id = timer
        timer.start()

    def update_display(self) -> None:
        frame = self.frames[self.current_frame] if self.frames else ""
        rendered_frame = (
            frame if self.render_indicator_verbatim else self.spinner_color_fn(frame)
        )
        indicator = f"{rendered_frame} " if frame else ""
        self.set_text(f"{indicator}{self.message_color_fn(self.message)}")
        if self.ui is not None:
            self.ui.request_render()

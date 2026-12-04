"""Differential TUI renderer."""

import asyncio
import os
import re
import threading
import time
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .component import CURSOR_MARKER, Component, FocusSettable, is_focusable
from .container import Container
from .images import (
    CellDimensions,
    delete_kitty_image,
    get_capabilities,
    is_image_line,
    set_cell_dimensions,
)
from .input.keys import is_key_release, matches_key
from .terminal_base import Terminal
from .terminal_colors import (
    RgbColor,
    TerminalColorScheme,
    is_osc11_background_color_response,
    parse_osc11_background_color,
    parse_terminal_color_scheme_report,
)
from .text.ansi import normalize_terminal_output
from .text.slice import extract_segments, slice_by_column, slice_with_width
from .text.width import visible_width

KITTY_SEQUENCE_PREFIX = "\x1b_G"
DOUBLE_CLICK_INTERVAL_SECONDS = 0.5
_SGR_MOUSE_EVENT_RE = re.compile(r"\x1b\[<(\d+);(\d+);(\d+)([Mm])")

OverlayAnchor = str
SizeValue = int | str


def _set_focused(component: object | None, focused: bool) -> None:
    """Set focus through the component's setter, or its focus field."""
    if component is not None and isinstance(component, FocusSettable):
        component.set_focused(focused)
    elif is_focusable(component):
        component.focused = focused


@dataclass(frozen=True, slots=True)
class KittyImageHeader:
    """Parsed Kitty image placement parameters from one line."""

    ids: list[int]
    rows: int


def parse_kitty_image_header(line: str) -> KittyImageHeader | None:
    """Parse kitty image placement parameters from one rendered line."""
    sequence_start = line.find(KITTY_SEQUENCE_PREFIX)
    if sequence_start == -1:
        return None
    params_start = sequence_start + len(KITTY_SEQUENCE_PREFIX)
    params_end = line.find(";", params_start)
    if params_end == -1:
        return None

    ids: list[int] = []
    rows = 1
    for param in line[params_start:params_end].split(","):
        key, _, value = param.partition("=")
        if not value:
            continue
        try:
            number_value = int(value)
        except ValueError:
            continue
        if number_value <= 0 or number_value > 0xFFFFFFFF:
            continue
        if key == "i":
            ids.append(number_value)
        elif key == "r":
            rows = number_value
    return KittyImageHeader(ids, rows)


def extract_kitty_image_ids(line: str) -> list[int]:
    """Return the Kitty image ids referenced by ``line``."""
    header = parse_kitty_image_header(line)
    return [] if header is None else header.ids


def extract_kitty_image_rows(line: str) -> int:
    """Return the number of rows reserved by a Kitty image on ``line``."""
    header = parse_kitty_image_header(line)
    return 1 if header is None else header.rows


@dataclass(slots=True)
class OverlayMargin:
    """Insets applied when resolving overlay bounds."""

    top: int = 0
    right: int = 0
    bottom: int = 0
    left: int = 0


@dataclass(slots=True)
class OverlayOptions:
    """Placement, sizing, and capture options for an overlay."""

    width: SizeValue | None = None
    min_width: int | None = None
    max_height: SizeValue | None = None
    anchor: OverlayAnchor = "center"
    offset_x: int | None = None
    offset_y: int | None = None
    row: SizeValue | None = None
    col: SizeValue | None = None
    margin: OverlayMargin | int | None = None
    visible: Callable[[int, int], bool] | None = None
    non_capturing: bool = False


@dataclass(slots=True)
class OverlayUnfocusOptions:
    """Options for releasing overlay focus."""

    target: Component | None = None


class OverlayHandle(Protocol):
    """Handle returned by :meth:`TUI.show_overlay`."""

    def hide(self) -> None: ...

    def set_hidden(self, hidden: bool) -> None: ...

    def is_hidden(self) -> bool: ...

    def focus(self) -> None: ...

    def unfocus(self, options: OverlayUnfocusOptions | None = None) -> None: ...

    def is_focused(self) -> bool: ...


@dataclass(slots=True)
class _OverlayStackEntry:
    component: Component
    options: OverlayOptions
    pre_focus: Component | None
    hidden: bool = False
    focus_order: int = 0


@dataclass(slots=True)
class _OverlayRender:
    overlay_lines: list[str]
    row: int
    col: int
    width: int


InputListenerResult = dict[str, Any] | None
InputListener = Callable[[str], InputListenerResult]


def _parse_size_value(value: SizeValue | None, reference_size: int) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    match = re.fullmatch(r"(\d+(?:\.\d+)?)%", value)
    if match:
        return int(reference_size * float(match.group(1)) / 100)
    return None


def _is_termux_session() -> bool:
    return bool(os.environ.get("TERMUX_VERSION"))


class _OverlayFocusRestore:
    """Focus-restore state machine mirrored from the upstream implementation."""

    def __init__(self) -> None:
        self.status: str = "inactive"
        self.overlay: _OverlayStackEntry | None = None
        self.blocked_by: Component | None = None
        self.resume_status: str = "restore-overlay"
        self.resume_target: Component | None = None

    def reset(self) -> None:
        self.status = "inactive"
        self.overlay = None
        self.blocked_by = None
        self.resume_status = "restore-overlay"
        self.resume_target = None


@dataclass(slots=True)
class _PendingOsc11Query:
    settled: bool = False
    future: asyncio.Future[RgbColor | None] | None = None
    timer: asyncio.TimerHandle | None = None


class TUI(Container):
    """Main TUI with inline differential rendering."""

    MIN_RENDER_INTERVAL_MS = 16
    SEGMENT_RESET = "\x1b[0m\x1b]8;;\x07"

    def __init__(
        self, terminal: Terminal, show_hardware_cursor: bool | None = None
    ) -> None:
        """Create a renderer bound to ``terminal``."""
        super().__init__()
        self._terminal = terminal
        self.previous_lines: list[str] = []
        self.previous_kitty_image_ids: list[int] = []
        self.previous_width = 0
        self.previous_height = 0
        self.focused_component: Component | None = None
        self.input_listeners: list[InputListener] = []
        self._debug_listeners: list[Callable[[], None]] = []
        self.render_requested = False
        self.render_timer: asyncio.TimerHandle | threading.Timer | None = None
        self.last_render_at = 0.0
        self.cursor_row = 0
        self.hardware_cursor_row = 0
        self.show_hardware_cursor = os.environ.get("SEED_HARDWARE_CURSOR") == "1"
        if show_hardware_cursor is not None:
            self.show_hardware_cursor = show_hardware_cursor
        self._clear_on_shrink: list[bool] = [
            os.environ.get("SEED_CLEAR_ON_SHRINK") == "1"
        ]
        self.max_lines_rendered = 0
        self.previous_viewport_top = 0
        self.full_redraw_count = 0
        self.stopped = False
        self.pending_osc11_background_replies = 0
        self.pending_osc11_background_queries: list[_PendingOsc11Query] = []
        self._terminal_color_scheme_listeners: list[
            Callable[[TerminalColorScheme], None]
        ] = []
        self._terminal_color_scheme_notifications_enabled = False
        self.focus_order_counter = 0
        self.overlay_stack: list[_OverlayStackEntry] = []
        self.overlay_focus_restore = _OverlayFocusRestore()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._render_lock = threading.RLock()
        self._last_mouse_press_at = 0.0
        self._last_mouse_press_x = -1
        self._last_mouse_press_y = -1

    # ------------------------------------------------------------------
    # Simple accessors
    # ------------------------------------------------------------------

    def set_show_hardware_cursor(self, enabled: bool) -> None:
        if self.show_hardware_cursor == enabled:
            return
        self.show_hardware_cursor = enabled
        if not enabled:
            self._terminal.hide_cursor()
        self.request_render()

    def set_clear_on_shrink(self, enabled: bool) -> None:
        self._clear_on_shrink[0] = enabled

    @property
    def on_debug(self) -> Callable[[], None] | None:
        """Current debug listener, if any."""
        return self._debug_listeners[0] if self._debug_listeners else None

    def set_on_debug(self, listener: Callable[[], None] | None) -> None:
        """Replace the debug listener."""
        self._debug_listeners = [listener] if listener is not None else []

    def terminal_size(self) -> tuple[int, int]:
        """Current terminal size in columns and rows."""
        return self._terminal.columns, self._terminal.rows

    def set_title(self, title: str) -> None:
        """Update the terminal title."""
        self._terminal.set_title(title)

    def set_progress(self, active: bool) -> None:
        """Hint progress activity to the terminal."""
        self._terminal.set_progress(active)

    async def drain_input(self, timeout_ms: int) -> None:
        """Drain pending terminal input."""
        await self._terminal.drain_input(timeout_ms)

    # ------------------------------------------------------------------
    # Scheduling
    # ------------------------------------------------------------------

    def _call_soon(self, fn: Callable[[], None]) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(fn)
        else:
            fn()

    def _call_later(self, delay: float, fn: Callable[[], None]) -> Any:
        loop = self._loop
        if loop is not None and loop.is_running():
            handle = loop.call_later(delay, fn)
            self.render_timer = handle
            return handle
        timer = threading.Timer(delay, fn)
        timer.daemon = True
        self.render_timer = timer
        timer.start()
        return timer

    def request_render(self, force: bool = False) -> None:
        if force:
            self.previous_lines = []
            self.previous_width = -1
            self.previous_height = -1
            self.cursor_row = 0
            self.hardware_cursor_row = 0
            self.max_lines_rendered = 0
            self.previous_viewport_top = 0
            self._cancel_render_timer()
            self.render_requested = True
            self._call_soon(self._render_immediately)
            return

        if self.render_requested:
            return
        self.render_requested = True
        self._call_soon(self._schedule_render)

    def _cancel_render_timer(self) -> None:
        timer = self.render_timer
        self.render_timer = None
        if isinstance(timer, threading.Timer) or timer is not None:
            timer.cancel()

    def _render_immediately(self) -> None:
        with self._render_lock:
            if self.stopped or not self.render_requested:
                return
            self.render_requested = False
            self.last_render_at = time.monotonic()
            self.do_render()

    def _schedule_render(self) -> None:
        with self._render_lock:
            if (
                self.stopped
                or self.render_timer is not None
                or not self.render_requested
            ):
                return
            elapsed = (time.monotonic() - self.last_render_at) * 1000.0
            delay = max(0.0, (self.MIN_RENDER_INTERVAL_MS - elapsed) / 1000.0)

            def fire() -> None:
                self.render_timer = None
                with self._render_lock:
                    if self.stopped or not self.render_requested:
                        return
                    self.render_requested = False
                    self.last_render_at = time.monotonic()
                    self.do_render()
                    if self.render_requested:
                        self._schedule_render()

            self._call_later(delay, fire)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        self.stopped = False
        self._terminal.start(
            lambda data: self._handle_forwarded_input(data),
            lambda: self.request_render(),
        )
        self._terminal.hide_cursor()
        if self._terminal_color_scheme_notifications_enabled:
            self._terminal.write("\x1b[?2031h")
        self.query_cell_size()
        self.request_render()

    def _handle_forwarded_input(self, data: str) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(lambda: self.handle_input(data))
        else:
            self.handle_input(data)

    def stop(self) -> None:
        self.stopped = True
        self._cancel_render_timer()
        if self._terminal_color_scheme_notifications_enabled:
            self._terminal.write("\x1b[?2031l")
        if self.previous_lines:
            target_row = len(self.previous_lines)
            line_diff = target_row - self.hardware_cursor_row
            if line_diff > 0:
                self._terminal.write(f"\x1b[{line_diff}B")
            elif line_diff < 0:
                self._terminal.write(f"\x1b[{-line_diff}A")
            self._terminal.write("\r\n")
        self._terminal.show_cursor()
        self._terminal.stop()

    # ------------------------------------------------------------------
    # Input
    # ------------------------------------------------------------------

    def add_input_listener(self, listener: InputListener) -> Callable[[], None]:
        self.input_listeners.append(listener)

        def remove() -> None:
            self.remove_input_listener(listener)

        return remove

    def remove_input_listener(self, listener: InputListener) -> None:
        with suppress(ValueError):
            self.input_listeners.remove(listener)

    def on_terminal_color_scheme_change(
        self, listener: Callable[[TerminalColorScheme], None]
    ) -> Callable[[], None]:
        self._terminal_color_scheme_listeners.append(listener)

        def remove() -> None:
            with suppress(ValueError):
                self._terminal_color_scheme_listeners.remove(listener)

        return remove

    def set_terminal_color_scheme_notifications(self, enabled: bool) -> None:
        if self._terminal_color_scheme_notifications_enabled == enabled:
            return
        self._terminal_color_scheme_notifications_enabled = enabled
        if not self.stopped:
            self._terminal.write("\x1b[?2031h" if enabled else "\x1b[?2031l")

    def handle_input(self, data: str) -> None:
        if self.consume_osc11_background_response(data):
            return
        if self.consume_terminal_color_scheme_report(data):
            return
        if self.handle_mouse_input(data):
            return

        if self.input_listeners:
            current = data
            for listener in list(self.input_listeners):
                result = listener(current)
                if result and result.get("consume"):
                    return
                if result and result.get("data") is not None:
                    current = result["data"]
            if not current:
                return
            data = current

        if self.consume_cell_size_response(data):
            return

        if matches_key(data, "shift+ctrl+d"):
            for listener in self._debug_listeners:
                listener()
            return

        focused_overlay = next(
            (o for o in self.overlay_stack if o.component is self.focused_component),
            None,
        )
        if focused_overlay is not None and not self.is_overlay_visible(focused_overlay):
            top_visible = self.get_topmost_visible_overlay()
            if top_visible is not None:
                self.set_focus(top_visible.component)
            else:
                self.set_focus_internal(focused_overlay.pre_focus, preserve=True)

        focus_is_overlay = any(
            o.component is self.focused_component for o in self.overlay_stack
        )
        if not focus_is_overlay:
            restore_state = self.get_visible_overlay_focus_restore()
            if restore_state.status == "eligible" and restore_state.overlay is not None:
                self.set_focus(restore_state.overlay.component)
            elif (
                restore_state.status == "blocked"
                and restore_state.blocked_by is not self.focused_component
                and restore_state.overlay is not None
            ):
                if restore_state.resume_status == "restore-overlay":
                    self.set_focus(restore_state.overlay.component)
                else:
                    self.clear_overlay_focus_restore()
                    self.set_focus(restore_state.resume_target)

        focused = self.focused_component
        if focused is not None:
            handler = getattr(focused, "handle_input", None)
            if callable(handler):
                if is_key_release(data) and not getattr(
                    focused, "wants_key_release", False
                ):
                    return
                handler(data)
                self.request_render()

    def handle_mouse_input(self, data: str) -> bool:
        """Consume SGR mouse reports and dispatch left-button presses."""
        match = _SGR_MOUSE_EVENT_RE.fullmatch(data)
        if match is None:
            return False
        button = int(match.group(1))
        x = int(match.group(2)) - 1
        y = int(match.group(3)) - 1
        if match.group(4) == "M" and button == 0:
            self.handle_mouse_left_press(x, y)
        # Consume every mouse report so it never reaches the focused editor as
        # ordinary text; release/motion/wheel events are currently ignored.
        return True

    def handle_mouse_left_press(self, x: int, y: int) -> bool:
        """Dispatch only when two left presses land at the same position quickly."""
        now = time.monotonic()
        is_double = (
            now - self._last_mouse_press_at <= DOUBLE_CLICK_INTERVAL_SECONDS
            and abs(x - self._last_mouse_press_x) <= 1
            and abs(y - self._last_mouse_press_y) <= 1
        )
        self._last_mouse_press_at = now
        self._last_mouse_press_x = x
        self._last_mouse_press_y = y
        if not is_double:
            return False
        self._last_mouse_press_at = 0.0
        return self.dispatch_click(x, y)

    def dispatch_click(self, x: int, y: int) -> bool:
        """Dispatch a terminal click at viewport coordinates to a component."""
        if x < 0 or y < 0 or y >= self._terminal.rows:
            return False
        screen_row = self.previous_viewport_top + y
        if self.dispatch_overlay_click(x, y, screen_row):
            return True
        target = self.find_click_target(screen_row)
        if target is None:
            return False
        component, start = target
        handler = getattr(component, "handle_double_click", None)
        if not callable(handler):
            handler = getattr(component, "handle_click", None)
        if not callable(handler):
            return False
        width = self.previous_width or self._terminal.columns
        if not handler(x, screen_row - start, width):
            return False
        self.request_render()
        return True

    def dispatch_overlay_click(self, x: int, y: int, screen_row: int) -> bool:
        """Dispatch a click to the topmost visible non-capturing-safe overlay."""
        width = self._terminal.columns
        height = self._terminal.rows
        visible = [
            entry
            for entry in self.overlay_stack
            if self.is_overlay_visible(entry) and not entry.options.non_capturing
        ]
        if not visible:
            return False
        visible.sort(key=lambda entry: entry.focus_order, reverse=True)
        for entry in visible:
            overlay_width, _row, col, max_height = self.resolve_overlay_layout(
                entry.options, 0, width, height
            )
            lines = entry.component.render(overlay_width)
            if max_height is not None:
                lines = lines[:max_height]
            overlay_width, row, col, _max_height = self.resolve_overlay_layout(
                entry.options, len(lines), width, height
            )
            top = self.previous_viewport_top + row
            if not (
                top <= screen_row < top + len(lines) and col <= x < col + overlay_width
            ):
                continue
            targets, _end = self.collect_click_targets(
                entry.component, overlay_width, 0
            )
            for start, end, component in targets:
                if start <= screen_row - top < end:
                    handler = getattr(component, "handle_double_click", None)
                    if not callable(handler):
                        handler = getattr(component, "handle_click", None)
                    if callable(handler) and handler(
                        x - col, screen_row - top - start, overlay_width
                    ):
                        self.request_render()
                    return True
            # Click inside a non-capturing-safe overlay is consumed even when no
            # component handles it, so it cannot reach the underlying chat.
            return True
        return False

    def find_click_target(self, row: int) -> tuple[Component, int] | None:
        """Return the clickable component covering absolute rendered line ``row``."""
        width = self.previous_width or self._terminal.columns
        offset = 0
        for child in self.children:
            targets, offset = self.collect_click_targets(child, width, offset)
            for start, end, component in targets:
                if start <= row < end:
                    return component, start
        return None

    def collect_click_targets(
        self, component: Component, width: int, start: int
    ) -> tuple[list[tuple[int, int, Component]], int]:
        """Recursively collect line ranges owned by components with ``handle_click``."""
        handler = getattr(component, "handle_click", None)
        if callable(handler):
            end = start + len(component.render(width))
            return [(start, end, component)], end
        if (
            isinstance(component, Container)
            and type(component).render is Container.render
        ):
            targets: list[tuple[int, int, Component]] = []
            offset = start
            for child in component.children:
                child_targets, offset = self.collect_click_targets(child, width, offset)
                targets.extend(child_targets)
            return targets, offset
        return [], start + len(component.render(width))

    # ------------------------------------------------------------------
    # Terminal reports
    # ------------------------------------------------------------------

    def consume_osc11_background_response(self, data: str) -> bool:
        if self.pending_osc11_background_replies <= 0:
            return False
        if not is_osc11_background_color_response(data):
            return False

        rgb = parse_osc11_background_color(data)
        self.pending_osc11_background_replies -= 1
        query = (
            self.pending_osc11_background_queries.pop(0)
            if self.pending_osc11_background_queries
            else None
        )
        if query is not None and not query.settled:
            query.settled = True
            if query.timer is not None:
                query.timer.cancel()
                query.timer = None
            if query.future is not None and not query.future.done():
                query.future.set_result(rgb)
            query.future = None
        return True

    def consume_terminal_color_scheme_report(self, data: str) -> bool:
        scheme = parse_terminal_color_scheme_report(data)
        if scheme is None:
            return False
        for listener in list(self._terminal_color_scheme_listeners):
            listener(scheme)
        return True

    def consume_cell_size_response(self, data: str) -> bool:
        match = re.fullmatch(r"\x1b\[6;(\d+);(\d+)t", data)
        if match is None:
            return False
        height_px = int(match.group(1))
        width_px = int(match.group(2))
        if height_px <= 0 or width_px <= 0:
            return True
        set_cell_dimensions(CellDimensions(width_px=width_px, height_px=height_px))
        self.invalidate()
        self.request_render()
        return True

    def query_cell_size(self) -> None:
        if get_capabilities().images is None:
            return
        self._terminal.write("\x1b[16t")

    # ------------------------------------------------------------------
    # Focus management
    # ------------------------------------------------------------------

    def set_focus(self, component: Component | None) -> None:
        self.set_focus_internal(component, preserve=False)

    def set_focus_internal(
        self, component: Component | None, *, preserve: bool
    ) -> None:
        previous_focus = self.focused_component
        next_focus = component
        previous_focused_overlay = None
        if previous_focus is not None:
            previous_focused_overlay = next(
                (
                    e
                    for e in self.overlay_stack
                    if e.component is previous_focus and self.is_overlay_visible(e)
                ),
                None,
            )
        next_focus_is_overlay = next_focus is not None and any(
            e.component is next_focus for e in self.overlay_stack
        )
        restore_state = self.get_visible_overlay_focus_restore()

        if next_focus is not None and not next_focus_is_overlay:
            if (
                restore_state.status == "blocked"
                and restore_state.blocked_by is previous_focus
            ):
                if (
                    restore_state.resume_status == "focus-target"
                    or not self.is_component_mounted(restore_state.blocked_by)
                ):
                    next_focus = self.resolve_blocked_overlay_focus_resume(
                        restore_state
                    )
                else:
                    self.overlay_focus_restore.status = "blocked"
                    self.overlay_focus_restore.overlay = restore_state.overlay
                    self.overlay_focus_restore.blocked_by = next_focus
                    self.overlay_focus_restore.resume_status = (
                        restore_state.resume_status
                    )
                    self.overlay_focus_restore.resume_target = (
                        restore_state.resume_target
                    )
            elif (
                previous_focused_overlay is not None
                and restore_state.status != "inactive"
                and restore_state.overlay is previous_focused_overlay
                and not self.is_overlay_focus_ancestor(
                    previous_focused_overlay, next_focus
                )
            ):
                self.overlay_focus_restore.status = "blocked"
                self.overlay_focus_restore.overlay = previous_focused_overlay
                self.overlay_focus_restore.blocked_by = next_focus
                self.overlay_focus_restore.resume_status = "restore-overlay"
                self.overlay_focus_restore.resume_target = None
        elif next_focus is None:
            if (
                restore_state.status == "blocked"
                and restore_state.blocked_by is previous_focus
            ):
                next_focus = self.resolve_blocked_overlay_focus_resume(restore_state)
            elif not preserve:
                self.clear_overlay_focus_restore()

        if is_focusable(self.focused_component):
            _set_focused(self.focused_component, False)

        self.focused_component = next_focus

        if is_focusable(next_focus):
            _set_focused(next_focus, True)

        focused_overlay = None
        if next_focus is not None:
            focused_overlay = next(
                (
                    e
                    for e in self.overlay_stack
                    if e.component is next_focus and self.is_overlay_visible(e)
                ),
                None,
            )
        if focused_overlay is not None:
            self.overlay_focus_restore.status = "eligible"
            self.overlay_focus_restore.overlay = focused_overlay
            self.overlay_focus_restore.blocked_by = None
            self.overlay_focus_restore.resume_status = "restore-overlay"
            self.overlay_focus_restore.resume_target = None

    def clear_overlay_focus_restore(self) -> None:
        self.overlay_focus_restore.reset()

    def clear_overlay_focus_restore_for(self, overlay: _OverlayStackEntry) -> None:
        state = self.overlay_focus_restore
        if state.status != "inactive" and state.overlay is overlay:
            self.clear_overlay_focus_restore()

    def resolve_blocked_overlay_focus_resume(
        self, restore_state: _OverlayFocusRestore
    ) -> Component | None:
        if restore_state.resume_status == "restore-overlay":
            return (
                restore_state.overlay.component
                if restore_state.overlay is not None
                else None
            )
        self.clear_overlay_focus_restore()
        return restore_state.resume_target

    def get_visible_overlay_focus_restore(self) -> _OverlayFocusRestore:
        state = self.overlay_focus_restore
        if state.status == "inactive":
            return state
        if state.overlay not in self.overlay_stack or not self.is_overlay_visible(
            state.overlay
        ):
            # Upstream returns a fresh inactive state without discarding the
            # stored restore entry: a temporarily invisible overlay must become
            # eligible again once it is visible.
            return _OverlayFocusRestore()
        return state

    def is_overlay_focus_ancestor(
        self, entry: _OverlayStackEntry, component: Component
    ) -> bool:
        visited: list[Component] = []
        current = entry.pre_focus
        while current is not None and not any(current is v for v in visited):
            visited.append(current)
            if current is component:
                return True
            parent = next(
                (o for o in self.overlay_stack if o.component is current), None
            )
            current = None if parent is None else parent.pre_focus
        return False

    def retarget_overlay_pre_focus(self, removed: _OverlayStackEntry) -> None:
        for overlay in self.overlay_stack:
            if overlay is not removed and overlay.pre_focus is removed.component:
                overlay.pre_focus = removed.pre_focus

    def is_component_mounted(self, component: Component | None) -> bool:
        if component is None:
            return False
        return any(self.contains_component(child, component) for child in self.children)

    def contains_component(self, root: Component, target: Component) -> bool:
        if root is target:
            return True
        if not isinstance(root, Container):
            return False
        return any(self.contains_component(child, target) for child in root.children)

    # ------------------------------------------------------------------
    # Overlays
    # ------------------------------------------------------------------

    def show_overlay(
        self, component: Component, options: OverlayOptions | None = None
    ) -> OverlayHandle:
        entry = _OverlayStackEntry(
            component=component,
            options=options if options is not None else OverlayOptions(),
            pre_focus=self.focused_component,
            hidden=False,
            focus_order=self._next_focus_order(),
        )
        self.overlay_stack.append(entry)
        if not entry.options.non_capturing and self.is_overlay_visible(entry):
            self.set_focus(component)
        self._terminal.hide_cursor()
        self.request_render()
        return _OverlayHandleImpl(self, entry)

    def hide_overlay(self) -> None:
        if not self.overlay_stack:
            return
        overlay = self.overlay_stack[-1]
        self.clear_overlay_focus_restore_for(overlay)
        self.retarget_overlay_pre_focus(overlay)
        self.overlay_stack.pop()
        if self.focused_component is overlay.component:
            top_visible = self.get_topmost_visible_overlay()
            self.set_focus(
                top_visible.component if top_visible is not None else overlay.pre_focus
            )
        if not self.overlay_stack:
            self._terminal.hide_cursor()
        self.request_render()

    def has_overlay(self) -> bool:
        return any(self.is_overlay_visible(o) for o in self.overlay_stack)

    def is_overlay_visible(self, entry: _OverlayStackEntry) -> bool:
        if entry.hidden:
            return False
        visible = entry.options.visible
        if visible is not None:
            return visible(self._terminal.columns, self._terminal.rows)
        return True

    def get_topmost_visible_overlay(self) -> _OverlayStackEntry | None:
        topmost: _OverlayStackEntry | None = None
        for overlay in self.overlay_stack:
            if overlay.options.non_capturing or not self.is_overlay_visible(overlay):
                continue
            if topmost is None or overlay.focus_order > topmost.focus_order:
                topmost = overlay
        return topmost

    def _next_focus_order(self) -> int:
        self.focus_order_counter += 1
        return self.focus_order_counter

    def invalidate(self) -> None:
        super().invalidate()
        for overlay in self.overlay_stack:
            invalidate = getattr(overlay.component, "invalidate", None)
            if callable(invalidate):
                invalidate()

    # ------------------------------------------------------------------
    # Overlay layout and compositing
    # ------------------------------------------------------------------

    def resolve_overlay_layout(
        self,
        options: OverlayOptions | None,
        overlay_height: int,
        term_width: int,
        term_height: int,
    ) -> tuple[int, int, int, int | None]:
        opt = options or OverlayOptions()
        if isinstance(opt.margin, int):
            margin_top = margin_right = margin_bottom = margin_left = max(0, opt.margin)
        else:
            margin = opt.margin or OverlayMargin()
            margin_top = max(0, margin.top)
            margin_right = max(0, margin.right)
            margin_bottom = max(0, margin.bottom)
            margin_left = max(0, margin.left)

        avail_width = max(1, term_width - margin_left - margin_right)
        avail_height = max(1, term_height - margin_top - margin_bottom)

        width = _parse_size_value(opt.width, term_width)
        if width is None:
            width = min(80, avail_width)
        if opt.min_width is not None:
            width = max(width, opt.min_width)
        width = max(1, min(width, avail_width))

        max_height = _parse_size_value(opt.max_height, term_height)
        if max_height is not None:
            max_height = max(1, min(max_height, avail_height))

        effective_height = (
            min(overlay_height, max_height)
            if max_height is not None
            else overlay_height
        )

        if opt.row is not None:
            if isinstance(opt.row, str):
                match = re.fullmatch(r"(\d+(?:\.\d+)?)%", opt.row)
                if match:
                    max_row = max(0, avail_height - effective_height)
                    row = margin_top + int(max_row * float(match.group(1)) / 100)
                else:
                    row = self.resolve_anchor_row(
                        "center", effective_height, avail_height, margin_top
                    )
            else:
                row = opt.row
        else:
            row = self.resolve_anchor_row(
                opt.anchor, effective_height, avail_height, margin_top
            )

        if opt.col is not None:
            if isinstance(opt.col, str):
                match = re.fullmatch(r"(\d+(?:\.\d+)?)%", opt.col)
                if match:
                    max_col = max(0, avail_width - width)
                    col = margin_left + int(max_col * float(match.group(1)) / 100)
                else:
                    col = self.resolve_anchor_col(
                        "center", width, avail_width, margin_left
                    )
            else:
                col = opt.col
        else:
            col = self.resolve_anchor_col(opt.anchor, width, avail_width, margin_left)

        if opt.offset_y is not None:
            row += opt.offset_y
        if opt.offset_x is not None:
            col += opt.offset_x

        row = max(margin_top, min(row, term_height - margin_bottom - effective_height))
        col = max(margin_left, min(col, term_width - margin_right - width))
        return width, row, col, max_height

    def resolve_anchor_row(
        self, anchor: OverlayAnchor, height: int, avail_height: int, margin_top: int
    ) -> int:
        if anchor in ("top-left", "top-center", "top-right"):
            return margin_top
        if anchor in ("bottom-left", "bottom-center", "bottom-right"):
            return margin_top + avail_height - height
        return margin_top + (avail_height - height) // 2

    def resolve_anchor_col(
        self, anchor: OverlayAnchor, width: int, avail_width: int, margin_left: int
    ) -> int:
        if anchor in ("top-left", "left-center", "bottom-left"):
            return margin_left
        if anchor in ("top-right", "right-center", "bottom-right"):
            return margin_left + avail_width - width
        return margin_left + (avail_width - width) // 2

    def composite_overlays(
        self, lines: list[str], term_width: int, term_height: int
    ) -> list[str]:
        if not self.overlay_stack:
            return lines
        result = list(lines)
        rendered: list[_OverlayRender] = []
        min_lines_needed = len(result)

        visible_entries = [e for e in self.overlay_stack if self.is_overlay_visible(e)]
        visible_entries.sort(key=lambda e: e.focus_order)
        for entry in visible_entries:
            width, _row, _col, max_height = self.resolve_overlay_layout(
                entry.options, 0, term_width, term_height
            )
            overlay_lines = entry.component.render(width)
            if max_height is not None and len(overlay_lines) > max_height:
                overlay_lines = overlay_lines[:max_height]
            _width, row, col, _max_height = self.resolve_overlay_layout(
                entry.options, len(overlay_lines), term_width, term_height
            )
            rendered.append(_OverlayRender(overlay_lines, row, col, width))
            min_lines_needed = max(min_lines_needed, row + len(overlay_lines))

        working_height = max(len(result), term_height, min_lines_needed)
        while len(result) < working_height:
            result.append("")

        viewport_start = max(0, working_height - term_height)
        for render in rendered:
            for i, overlay_line in enumerate(render.overlay_lines):
                idx = viewport_start + render.row + i
                if 0 <= idx < len(result):
                    truncated = overlay_line
                    if visible_width(overlay_line) > render.width:
                        truncated = slice_by_column(overlay_line, 0, render.width, True)
                    result[idx] = self.composite_line_at(
                        result[idx], truncated, render.col, render.width, term_width
                    )
        return result

    def apply_line_resets(self, lines: list[str]) -> list[str]:
        for i, line in enumerate(lines):
            if not is_image_line(line):
                lines[i] = normalize_terminal_output(line) + self.SEGMENT_RESET
        return lines

    def collect_kitty_image_ids(self, lines: list[str]) -> list[int]:
        ids: list[int] = []
        seen: set[int] = set()
        for line in lines:
            for image_id in extract_kitty_image_ids(line):
                if image_id not in seen:
                    seen.add(image_id)
                    ids.append(image_id)
        return ids

    def delete_kitty_images(self, ids: Iterable[int]) -> str:
        return "".join(delete_kitty_image(image_id) for image_id in ids)

    def get_kitty_image_reserved_rows(
        self, lines: list[str], index: int, max_index: int | None = None
    ) -> int:
        if max_index is None:
            max_index = len(lines) - 1
        rows = extract_kitty_image_rows(lines[index] if index < len(lines) else "")
        if rows <= 1:
            return 1
        max_rows = min(rows, max_index - index + 1, len(lines) - index)
        reserved_rows = 1
        while reserved_rows < max_rows:
            line = (
                lines[index + reserved_rows]
                if index + reserved_rows < len(lines)
                else ""
            )
            if is_image_line(line) or visible_width(line) > 0:
                break
            reserved_rows += 1
        return reserved_rows

    def expand_changed_range_for_kitty_images(
        self, first_changed: int, last_changed: int, new_lines: list[str]
    ) -> tuple[int, int]:
        expanded_first = first_changed
        expanded_last = last_changed

        def expand_for(lines: list[str]) -> None:
            nonlocal expanded_first, expanded_last
            for i, line in enumerate(lines):
                if not extract_kitty_image_ids(line):
                    continue
                block_end = i + self.get_kitty_image_reserved_rows(lines, i) - 1
                if i >= first_changed or (
                    i <= last_changed and block_end >= first_changed
                ):
                    expanded_first = min(expanded_first, i)
                    expanded_last = max(expanded_last, block_end)

        expand_for(self.previous_lines)
        expand_for(new_lines)
        return expanded_first, expanded_last

    def delete_changed_kitty_images(self, first_changed: int, last_changed: int) -> str:
        if first_changed < 0 or last_changed < first_changed:
            return ""
        ids: list[int] = []
        seen: set[int] = set()
        max_line = min(last_changed, len(self.previous_lines) - 1)
        for i in range(first_changed, max_line + 1):
            line = self.previous_lines[i] if i < len(self.previous_lines) else ""
            for image_id in extract_kitty_image_ids(line):
                if image_id not in seen:
                    seen.add(image_id)
                    ids.append(image_id)
        return self.delete_kitty_images(ids)

    def composite_line_at(
        self,
        base_line: str,
        overlay_line: str,
        start_col: int,
        overlay_width: int,
        total_width: int,
    ) -> str:
        if is_image_line(base_line):
            return base_line

        after_start = start_col + overlay_width
        base = extract_segments(
            base_line, start_col, after_start, total_width - after_start, True
        )
        overlay = slice_with_width(overlay_line, 0, overlay_width, True)

        before_pad = max(0, start_col - base.before_width)
        overlay_pad = max(0, overlay_width - overlay.width)
        actual_before_width = max(start_col, base.before_width)
        actual_overlay_width = max(overlay_width, overlay.width)
        after_target = max(0, total_width - actual_before_width - actual_overlay_width)
        after_pad = max(0, after_target - base.after_width)

        reset = self.SEGMENT_RESET
        result = (
            base.before
            + " " * before_pad
            + reset
            + overlay.text
            + " " * overlay_pad
            + reset
            + base.after
            + " " * after_pad
        )
        if visible_width(result) <= total_width:
            return result
        return slice_by_column(result, 0, total_width, True)

    def extract_cursor_position(
        self, lines: list[str], height: int
    ) -> tuple[int, int] | None:
        viewport_top = max(0, len(lines) - height)
        for row in range(len(lines) - 1, viewport_top - 1, -1):
            line = lines[row]
            marker_index = line.find(CURSOR_MARKER)
            if marker_index != -1:
                col = visible_width(line[:marker_index])
                lines[row] = (
                    line[:marker_index] + line[marker_index + len(CURSOR_MARKER) :]
                )
                return row, col
        return None

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    def do_render(self) -> None:
        if self.stopped:
            return
        width = self._terminal.columns
        height = self._terminal.rows
        width_changed = self.previous_width != 0 and self.previous_width != width
        height_changed = self.previous_height != 0 and self.previous_height != height
        previous_buffer_length = (
            self.previous_viewport_top + self.previous_height
            if self.previous_height > 0
            else height
        )
        prev_viewport_top = (
            max(0, previous_buffer_length - height)
            if height_changed
            else self.previous_viewport_top
        )
        viewport_top = prev_viewport_top
        hardware_cursor_row = self.hardware_cursor_row

        def compute_line_diff(target_row: int) -> int:
            current_screen_row = hardware_cursor_row - prev_viewport_top
            target_screen_row = target_row - viewport_top
            return target_screen_row - current_screen_row

        new_lines = self.render(width)
        if self.overlay_stack:
            new_lines = self.composite_overlays(new_lines, width, height)

        cursor_pos = self.extract_cursor_position(new_lines, height)
        new_lines = self.apply_line_resets(new_lines)

        def full_render(clear: bool) -> None:
            self.full_redraw_count += 1
            parts = ["\x1b[?2026h"]
            if clear:
                parts.append(self.delete_kitty_images(self.previous_kitty_image_ids))
                parts.append("\x1b[2J\x1b[H\x1b[3J")
            i = 0
            while i < len(new_lines):
                if i > 0:
                    parts.append("\r\n")
                line = new_lines[i]
                image_reserved_rows = (
                    self.get_kitty_image_reserved_rows(new_lines, i)
                    if is_image_line(line)
                    else 1
                )
                if 1 < image_reserved_rows <= height:
                    parts.append("\r\n" * (image_reserved_rows - 1))
                    parts.append(f"\x1b[{image_reserved_rows - 1}A")
                    parts.append(line)
                    parts.append(f"\x1b[{image_reserved_rows - 1}B")
                    i += image_reserved_rows
                    continue
                parts.append(line)
                i += 1
            parts.append("\x1b[?2026l")
            self._terminal.write("".join(parts))
            self.cursor_row = max(0, len(new_lines) - 1)
            self.hardware_cursor_row = self.cursor_row
            if clear:
                self.max_lines_rendered = len(new_lines)
            else:
                self.max_lines_rendered = max(self.max_lines_rendered, len(new_lines))
            buffer_length = max(height, len(new_lines))
            self.previous_viewport_top = max(0, buffer_length - height)
            self.position_hardware_cursor(cursor_pos, len(new_lines))
            self.previous_lines = new_lines
            self.previous_kitty_image_ids = self.collect_kitty_image_ids(new_lines)
            self.previous_width = width
            self.previous_height = height

        debug_redraw = os.environ.get("SEED_DEBUG_REDRAW") == "1"

        def log_redraw(reason: str) -> None:
            if not debug_redraw:
                return
            log_path = Path.home() / ".seed" / "agent" / "seed-debug.log"
            message = (
                f"[{time.strftime('%Y-%m-%dT%H:%M:%S')}] fullRender: {reason} "
                f"(prev={len(self.previous_lines)}, new={len(new_lines)}, height={height})\n"
            )
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as log:
                    log.write(message)
            except OSError:
                pass

        if not self.previous_lines and not width_changed and not height_changed:
            log_redraw("first render")
            full_render(False)
            return

        if width_changed:
            log_redraw(f"terminal width changed ({self.previous_width} -> {width})")
            full_render(True)
            return

        if height_changed and not _is_termux_session():
            log_redraw(f"terminal height changed ({self.previous_height} -> {height})")
            full_render(True)
            return

        if (
            self._clear_on_shrink[0]
            and len(new_lines) < self.max_lines_rendered
            and not self.overlay_stack
        ):
            log_redraw(f"clearOnShrink (maxLinesRendered={self.max_lines_rendered})")
            full_render(True)
            return

        first_changed = -1
        last_changed = -1
        max_lines = max(len(new_lines), len(self.previous_lines))
        for i in range(max_lines):
            old_line = self.previous_lines[i] if i < len(self.previous_lines) else ""
            new_line = new_lines[i] if i < len(new_lines) else ""
            if old_line != new_line:
                if first_changed == -1:
                    first_changed = i
                last_changed = i
        appended_lines = len(new_lines) > len(self.previous_lines)
        if appended_lines:
            if first_changed == -1:
                first_changed = len(self.previous_lines)
            last_changed = len(new_lines) - 1
        if first_changed != -1:
            first_changed, last_changed = self.expand_changed_range_for_kitty_images(
                first_changed, last_changed, new_lines
            )
        append_start = (
            appended_lines
            and first_changed == len(self.previous_lines)
            and first_changed > 0
        )

        if first_changed == -1:
            self.position_hardware_cursor(cursor_pos, len(new_lines))
            self.previous_viewport_top = prev_viewport_top
            self.previous_height = height
            return

        if first_changed >= len(new_lines):
            if len(self.previous_lines) > len(new_lines):
                parts = ["\x1b[?2026h"]
                parts.append(
                    self.delete_changed_kitty_images(first_changed, last_changed)
                )
                target_row = max(0, len(new_lines) - 1)
                if target_row < prev_viewport_top:
                    log_redraw(
                        f"deleted lines moved viewport up ({target_row} < {prev_viewport_top})"
                    )
                    full_render(True)
                    return
                line_diff = compute_line_diff(target_row)
                if line_diff > 0:
                    parts.append(f"\x1b[{line_diff}B")
                elif line_diff < 0:
                    parts.append(f"\x1b[{-line_diff}A")
                parts.append("\r")
                extra_lines = len(self.previous_lines) - len(new_lines)
                if extra_lines > height:
                    log_redraw(f"extraLines > height ({extra_lines} > {height})")
                    full_render(True)
                    return
                clear_start_offset = 0 if not new_lines else 1
                if extra_lines > 0 and clear_start_offset > 0:
                    parts.append(f"\x1b[{clear_start_offset}B")
                for i in range(extra_lines):
                    parts.append("\r\x1b[2K")
                    if i < extra_lines - 1:
                        parts.append("\x1b[1B")
                move_back = max(0, extra_lines - 1 + clear_start_offset)
                if move_back > 0:
                    parts.append(f"\x1b[{move_back}A")
                parts.append("\x1b[?2026l")
                self._terminal.write("".join(parts))
                self.cursor_row = target_row
                self.hardware_cursor_row = target_row
            self.position_hardware_cursor(cursor_pos, len(new_lines))
            self.previous_lines = new_lines
            self.previous_kitty_image_ids = self.collect_kitty_image_ids(new_lines)
            self.previous_width = width
            self.previous_height = height
            self.previous_viewport_top = prev_viewport_top
            return

        if first_changed < prev_viewport_top:
            log_redraw(
                f"firstChanged < viewportTop ({first_changed} < {prev_viewport_top})"
            )
            full_render(True)
            return

        parts = ["\x1b[?2026h"]
        parts.append(self.delete_changed_kitty_images(first_changed, last_changed))
        prev_viewport_bottom = prev_viewport_top + height - 1
        move_target_row = first_changed - 1 if append_start else first_changed
        if move_target_row > prev_viewport_bottom:
            current_screen_row = max(
                0, min(height - 1, hardware_cursor_row - prev_viewport_top)
            )
            move_to_bottom = height - 1 - current_screen_row
            if move_to_bottom > 0:
                parts.append(f"\x1b[{move_to_bottom}B")
            scroll = move_target_row - prev_viewport_bottom
            parts.append("\r\n" * scroll)
            prev_viewport_top += scroll
            viewport_top += scroll
            hardware_cursor_row = move_target_row

        line_diff = compute_line_diff(move_target_row)
        if line_diff > 0:
            parts.append(f"\x1b[{line_diff}B")
        elif line_diff < 0:
            parts.append(f"\x1b[{-line_diff}A")
        parts.append("\r\n" if append_start else "\r")

        render_end = min(last_changed, len(new_lines) - 1)
        i = first_changed
        while i <= render_end:
            if i > first_changed:
                parts.append("\r\n")
            line = new_lines[i]
            is_image = is_image_line(line)
            image_reserved_rows = (
                self.get_kitty_image_reserved_rows(new_lines, i, render_end)
                if is_image
                else 1
            )
            if image_reserved_rows > 1:
                image_start_screen_row = i - viewport_top
                if (
                    image_start_screen_row < 0
                    or image_start_screen_row + image_reserved_rows > height
                ):
                    log_redraw(
                        "kitty image pre-clear would scroll "
                        f"({image_start_screen_row} + {image_reserved_rows} > {height})"
                    )
                    full_render(True)
                    return
                parts.append("\x1b[2K")
                for _row in range(1, image_reserved_rows):
                    parts.append("\r\n\x1b[2K")
                parts.append(f"\x1b[{image_reserved_rows - 1}A")
                parts.append(line)
                parts.append(f"\x1b[{image_reserved_rows - 1}B")
                i += image_reserved_rows
                continue

            parts.append("\x1b[2K")
            if not is_image and visible_width(line) > width:
                crash_log_path = Path.home() / ".seed" / "agent" / "seed-crash.log"
                crash_data = "\n".join(
                    [
                        f"Crash at {time.strftime('%Y-%m-%dT%H:%M:%S')}",
                        f"Terminal width: {width}",
                        f"Line {i} visible width: {visible_width(line)}",
                        "",
                        "=== All rendered lines ===",
                        *[
                            f"[{idx}] (w={visible_width(item)}) {item}"
                            for idx, item in enumerate(new_lines)
                        ],
                        "",
                    ]
                )
                try:
                    crash_log_path.parent.mkdir(parents=True, exist_ok=True)
                    crash_log_path.write_text(crash_data, encoding="utf-8")
                except OSError:
                    pass
                self.stop()
                raise RuntimeError(
                    f"Rendered line {i} exceeds terminal width "
                    f"({visible_width(line)} > {width}).\n\n"
                    "This is likely caused by a custom TUI component not truncating its output.\n"
                    "Use visibleWidth() to measure and truncateToWidth() to truncate lines.\n\n"
                    f"Debug log written to: {crash_log_path}"
                )
            parts.append(line)
            i += 1

        final_cursor_row = render_end
        if len(self.previous_lines) > len(new_lines):
            if render_end < len(new_lines) - 1:
                move_down = len(new_lines) - 1 - render_end
                parts.append(f"\x1b[{move_down}B")
                final_cursor_row = len(new_lines) - 1
            extra_lines = len(self.previous_lines) - len(new_lines)
            parts.append("\r\n\x1b[2K" * extra_lines)
            parts.append(f"\x1b[{extra_lines}A")

        parts.append("\x1b[?2026l")
        self._terminal.write("".join(parts))
        self.cursor_row = max(0, len(new_lines) - 1)
        self.hardware_cursor_row = final_cursor_row
        self.max_lines_rendered = max(self.max_lines_rendered, len(new_lines))
        self.previous_viewport_top = max(
            prev_viewport_top, final_cursor_row - height + 1
        )
        self.position_hardware_cursor(cursor_pos, len(new_lines))
        self.previous_lines = new_lines
        self.previous_kitty_image_ids = self.collect_kitty_image_ids(new_lines)
        self.previous_width = width
        self.previous_height = height

    def position_hardware_cursor(
        self, cursor_pos: tuple[int, int] | None, total_lines: int
    ) -> None:
        if cursor_pos is None or total_lines <= 0:
            self._terminal.hide_cursor()
            return

        target_row = max(0, min(cursor_pos[0], total_lines - 1))
        target_col = max(0, cursor_pos[1])

        row_delta = target_row - self.hardware_cursor_row
        parts: list[str] = []
        if row_delta > 0:
            parts.append(f"\x1b[{row_delta}B")
        elif row_delta < 0:
            parts.append(f"\x1b[{-row_delta}A")
        parts.append(f"\x1b[{target_col + 1}G")
        self._terminal.write("".join(parts))
        self.hardware_cursor_row = target_row
        if self.show_hardware_cursor:
            self._terminal.show_cursor()
        else:
            self._terminal.hide_cursor()

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    async def query_terminal_background_color(self, timeout_ms: int) -> RgbColor | None:
        loop = asyncio.get_running_loop()
        query = _PendingOsc11Query(future=loop.create_future())
        self.pending_osc11_background_queries.append(query)
        self.pending_osc11_background_replies += 1

        def timeout() -> None:
            if query.settled:
                return
            query.settled = True
            query.timer = None
            if query.future is not None and not query.future.done():
                query.future.set_result(None)
            query.future = None

        query.timer = loop.call_later(timeout_ms / 1000.0, timeout)
        self._terminal.write("\x1b]11;?\x07")
        future = query.future
        if future is None:
            return None
        return await future

    async def query_terminal_color_scheme(
        self, timeout_ms: int
    ) -> TerminalColorScheme | None:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[TerminalColorScheme | None] = loop.create_future()
        timer: list[asyncio.TimerHandle] = []

        def settle(scheme: TerminalColorScheme | None) -> None:
            if future.done():
                return
            if timer:
                timer[0].cancel()
            unsubscribe()
            future.set_result(scheme)

        unsubscribe = self.on_terminal_color_scheme_change(settle)
        timer.append(loop.call_later(timeout_ms / 1000.0, lambda: settle(None)))
        self._terminal.write("\x1b[?996n")
        return await future


class _OverlayHandleImpl(OverlayHandle):
    def __init__(self, tui: TUI, entry: _OverlayStackEntry) -> None:
        self._tui = tui
        self._entry = entry

    def hide(self) -> None:
        tui = self._tui
        entry = self._entry
        if entry in tui.overlay_stack:
            tui.clear_overlay_focus_restore_for(entry)
            tui.retarget_overlay_pre_focus(entry)
            tui.overlay_stack.remove(entry)
            if tui.focused_component is entry.component:
                top_visible = tui.get_topmost_visible_overlay()
                tui.set_focus(
                    top_visible.component
                    if top_visible is not None
                    else entry.pre_focus
                )
            if not tui.overlay_stack:
                tui._terminal.hide_cursor()
            tui.request_render()

    def set_hidden(self, hidden: bool) -> None:
        tui = self._tui
        entry = self._entry
        if entry.hidden == hidden:
            return
        entry.hidden = hidden
        if hidden:
            tui.clear_overlay_focus_restore_for(entry)
            if tui.focused_component is entry.component:
                top_visible = tui.get_topmost_visible_overlay()
                tui.set_focus(
                    top_visible.component
                    if top_visible is not None
                    else entry.pre_focus
                )
        elif not entry.options.non_capturing and tui.is_overlay_visible(entry):
            entry.focus_order = tui._next_focus_order()
            tui.set_focus(entry.component)
        tui.request_render()

    def is_hidden(self) -> bool:
        return self._entry.hidden

    def focus(self) -> None:
        tui = self._tui
        entry = self._entry
        if entry not in tui.overlay_stack or not tui.is_overlay_visible(entry):
            return
        entry.focus_order = tui._next_focus_order()
        tui.set_focus(entry.component)
        tui.request_render()

    def unfocus(self, options: OverlayUnfocusOptions | None = None) -> None:
        tui = self._tui
        entry = self._entry
        is_focused = tui.focused_component is entry.component
        restore_state = tui.overlay_focus_restore
        has_pending_restore = (
            restore_state.status != "inactive" and restore_state.overlay is entry
        )
        if not is_focused and not has_pending_restore:
            return
        if (
            restore_state.status == "blocked"
            and restore_state.overlay is entry
            and tui.focused_component is restore_state.blocked_by
        ):
            if options is not None:
                restore_state.resume_status = "focus-target"
                restore_state.resume_target = options.target
            else:
                tui.clear_overlay_focus_restore()
            tui.request_render()
            return
        tui.clear_overlay_focus_restore_for(entry)
        if is_focused or options is not None:
            top_visible = tui.get_topmost_visible_overlay()
            fallback = (
                top_visible.component
                if top_visible is not None and top_visible is not entry
                else entry.pre_focus
            )
            tui.set_focus(options.target if options is not None else fallback)
        tui.request_render()

    def is_focused(self) -> bool:
        return self._tui.focused_component is self._entry.component

"""从历史用户消息中选择分支点。"""

import threading
from collections.abc import Callable
from typing import Any, TypedDict

from coding_agent.theme import theme
from ui.tui import (
    Component,
    Container,
    Spacer,
    Text,
    get_keybindings,
    truncate_to_width,
)

from ..layout.dynamic_border import DynamicBorder


class UserMessageItem(TypedDict, total=False):
    """一条用户消息的展示数据。"""

    id: str  # Entry ID in the session
    text: str  # The message text
    timestamp: str  # Optional timestamp if available


class UserMessageList(Component):
    """Custom user message list component with selection."""

    def __init__(
        self, messages: list[UserMessageItem], initial_selected_id: str | None = None
    ) -> None:
        # Store messages in chronological order (oldest to newest)
        self.messages = messages
        initial_index = (
            next(
                (
                    i
                    for i, message in enumerate(messages)
                    if message["id"] == initial_selected_id
                ),
                -1,
            )
            if initial_selected_id
            else -1
        )
        # Start with selected message if provided, else default to the most recent
        self.selected_index = (
            initial_index if initial_index >= 0 else max(0, len(messages) - 1)
        )
        self.max_visible = 10  # Max messages visible
        self._callbacks: dict[str, Callable[..., Any] | None] = {}

    def _emit(self, name: str, *args: Any) -> Any:
        callback = self._callbacks.get(name)
        return callback(*args) if callback is not None else None

    def set_on_select(self, callback: Callable[[str], Any] | None) -> None:
        self._callbacks["select"] = callback

    def set_on_cancel(self, callback: Callable[[], None] | None) -> None:
        self._callbacks["cancel"] = callback

    def invalidate(self) -> None:
        """当前没有缓存状态需要失效。"""

    def render(self, width: int) -> list[str]:
        """渲染可见消息、位置元数据与滚动指示。"""
        lines: list[str] = []

        if len(self.messages) == 0:
            lines.append(theme.fg("muted", "  No user messages found"))
            return lines

        # Calculate visible range with scrolling
        start_index = max(
            0,
            min(
                self.selected_index - self.max_visible // 2,
                len(self.messages) - self.max_visible,
            ),
        )
        end_index = min(start_index + self.max_visible, len(self.messages))

        # Render visible messages (2 lines per message + blank line)
        for i in range(start_index, end_index):
            message = self.messages[i]
            is_selected = i == self.selected_index

            # Normalize message to single line
            normalized_message = (message.get("text") or "").replace("\n", " ").strip()

            # First line: cursor + message
            cursor = theme.fg("accent", "› ") if is_selected else "  "
            max_msg_width = width - 2  # Account for cursor (2 chars)
            truncated_msg = truncate_to_width(normalized_message, max_msg_width)
            message_line = cursor + (
                theme.bold(truncated_msg) if is_selected else truncated_msg
            )

            lines.append(message_line)

            # Second line: metadata (position in history)
            position = i + 1
            metadata = f"  Message {position} of {len(self.messages)}"
            metadata_line = theme.fg("muted", metadata)
            lines.append(metadata_line)
            lines.append("")  # Blank line between messages

        # Add scroll indicator if needed
        if start_index > 0 or end_index < len(self.messages):
            scroll_info = theme.fg(
                "muted", f"  ({self.selected_index + 1}/{len(self.messages)})"
            )
            lines.append(scroll_info)

        return lines

    def handle_input(self, key_data: str) -> None:
        """处理上下导航、确认与取消。"""
        kb = get_keybindings()
        # Up arrow - go to previous (older) message, wrap to bottom when at top
        if kb.matches(key_data, "tui.select.up"):
            self.selected_index = (
                len(self.messages) - 1
                if self.selected_index == 0
                else self.selected_index - 1
            )
        # Down arrow - go to next (newer) message, wrap to top when at bottom
        elif kb.matches(key_data, "tui.select.down"):
            self.selected_index = (
                0
                if self.selected_index == len(self.messages) - 1
                else self.selected_index + 1
            )
        # Enter - select message and branch
        elif kb.matches(key_data, "tui.select.confirm"):
            selected = self.messages[self.selected_index] if self.messages else None
            if selected is not None:
                self._emit("select", selected["id"])
        # Escape - cancel
        elif kb.matches(key_data, "tui.select.cancel"):
            self._emit("cancel")


class UserMessageSelectorComponent(Container):
    """Component that renders a user message selector for branching."""

    def __init__(
        self,
        messages: list[UserMessageItem],
        on_select: Callable[[str], Any],
        on_cancel: Callable[[], None],
        initial_selected_id: str | None = None,
    ) -> None:
        super().__init__()

        # Add header
        self.add_child(Spacer(1))
        self.add_child(Text(theme.bold("Fork from Message"), 1, 0))
        self.add_child(
            Text(
                theme.fg(
                    "muted",
                    "Select a user message to copy the active path up to that point into a new session",
                ),
                1,
                0,
            )
        )
        self.add_child(Spacer(1))
        self.add_child(DynamicBorder())
        self.add_child(Spacer(1))

        # Create message list
        self.messageList = UserMessageList(messages, initial_selected_id)
        self.messageList.set_on_select(on_select)
        self.messageList.set_on_cancel(on_cancel)

        self.add_child(self.messageList)

        # Add bottom border
        self.add_child(Spacer(1))
        self.add_child(DynamicBorder())

        # Auto-cancel if no messages
        if len(messages) == 0:
            timer = threading.Timer(0.1, on_cancel)
            timer.daemon = True
            timer.start()

    def get_message_list(self) -> UserMessageList:
        """返回底层消息列表。"""
        return self.messageList

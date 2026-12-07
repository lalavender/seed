"""会话选择器组件。"""

import asyncio
import math
import os
import re
import subprocess
import threading
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime
from typing import Any, Literal, cast

from agent.harness.session import SessionInfo, read_session_header
from coding_agent.keybinding_hints import key_hint, key_text
from coding_agent.theme import theme
from coding_agent.utils.async_utils import start_background
from ui.tui import (
    Component,
    Container,
    Focusable,
    Input,
    Spacer,
    Text,
    get_keybindings,
    truncate_to_width,
    visible_width,
)

from .....core.workspace import KeybindingsManager
from .....utils.paths import canonicalize_path as _canonicalize_path
from ..layout.dynamic_border import DynamicBorder
from .session_selector_search import (
    NameFilter,
    SortMode,
    filter_and_sort_sessions,
    has_session_name,
)

SessionScope = Literal["current", "all"]

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def shorten_path(path: str) -> str:
    home = os.path.expanduser("~")
    if not path:
        return path
    if path.startswith(home):
        return f"~{path[len(home) :]}"
    return path


def format_session_date(date: datetime) -> str:
    # ``session["modified"]`` 由 session_manager 统一构造为 UTC aware datetime，
    # 用本地 naive 的 ``datetime.now()`` 相减会直接抛 TypeError。
    now = datetime.now(UTC)
    diff_ms = (now - date).total_seconds() * 1000
    diff_mins = math.floor(diff_ms / 60000)
    diff_hours = math.floor(diff_ms / 3600000)
    diff_days = math.floor(diff_ms / 86400000)

    if diff_mins < 1:
        return "now"
    if diff_mins < 60:
        return f"{diff_mins}m"
    if diff_hours < 24:
        return f"{diff_hours}h"
    if diff_days < 7:
        return f"{diff_days}d"
    if diff_days < 30:
        return f"{math.floor(diff_days / 7)}w"
    if diff_days < 365:
        return f"{math.floor(diff_days / 30)}mo"
    return f"{math.floor(diff_days / 365)}y"


def canonicalize_path(path: str | None) -> str | None:
    if not path:
        return path
    return _canonicalize_path(path)


class SessionSelectorHeader(Component):
    def __init__(
        self,
        scope: SessionScope,
        sort_mode: SortMode,
        name_filter: NameFilter,
        request_render: Callable[[], None],
    ) -> None:
        self._state: dict[str, object] = {
            "scope": scope,
            "sort_mode": sort_mode,
            "name_filter": name_filter,
            "show_path": False,
            "confirmingDeletePath": None,
            "show_rename_hint": False,
        }
        self.request_render = request_render
        self.loading = False
        self.loadProgress: tuple[int, int] | None = None
        self.statusMessage: dict[str, str] | None = None
        self.statusTimeout: threading.Timer | None = None

    def set_scope(self, scope: SessionScope) -> None:
        self._state["scope"] = scope

    def set_sort_mode(self, sort_mode: SortMode) -> None:
        self._state["sort_mode"] = sort_mode

    def set_name_filter(self, name_filter: NameFilter) -> None:
        self._state["name_filter"] = name_filter

    def set_loading(self, loading: bool) -> None:
        self.loading = loading
        # Progress is scoped to the current load; clear whenever the loading state is set
        self.loadProgress = None

    def set_progress(self, loaded: int, total: int) -> None:
        self.loadProgress = (loaded, total)

    def set_show_path(self, show_path: bool) -> None:
        self._state["show_path"] = show_path

    def set_show_rename_hint(self, show: bool) -> None:
        self._state["show_rename_hint"] = show

    def set_confirming_delete_path(self, path: str | None) -> None:
        self._state["confirmingDeletePath"] = path

    def clear_status_timeout(self) -> None:
        if self.statusTimeout is None:
            return
        self.statusTimeout.cancel()
        self.statusTimeout = None

    def set_status_message(
        self, msg: dict[str, str] | None, auto_hide_ms: int | None = None
    ) -> None:
        self.clear_status_timeout()
        self.statusMessage = msg
        if msg is None or not auto_hide_ms:
            return

        def hide() -> None:
            self.statusMessage = None
            self.statusTimeout = None
            self.request_render()

        timer = threading.Timer(auto_hide_ms / 1000, hide)
        timer.daemon = True
        self.statusTimeout = timer
        timer.start()

    def invalidate(self) -> None:
        pass

    def render(self, width: int) -> list[str]:
        title = (
            "Resume Session (Current Folder)"
            if self._state["scope"] == "current"
            else "Resume Session (All)"
        )
        left_text = theme.bold(title)

        sort_label = (
            "Threaded"
            if self._state["sort_mode"] == "threaded"
            else ("Recent" if self._state["sort_mode"] == "recent" else "Fuzzy")
        )
        sort_text = theme.fg("muted", "Sort: ") + theme.fg("accent", sort_label)

        name_label = "All" if self._state["name_filter"] == "all" else "Named"
        name_text = theme.fg("muted", "Name: ") + theme.fg("accent", name_label)

        if self.loading:
            progress_text = (
                f"{self.loadProgress[0]}/{self.loadProgress[1]}"
                if self.loadProgress is not None
                else "..."
            )
            scope_text = f"{theme.fg('muted', '○ Current Folder | ')}{theme.fg('accent', f'Loading {progress_text}')}"
        elif self._state["scope"] == "current":
            scope_text = f"{theme.fg('accent', '◉ Current Folder')}{theme.fg('muted', ' | ○ All')}"
        else:
            scope_text = f"{theme.fg('muted', '○ Current Folder | ')}{theme.fg('accent', '◉ All')}"

        right_text = truncate_to_width(
            f"{scope_text}  {name_text}  {sort_text}", width, ""
        )
        available_left = max(0, width - visible_width(right_text) - 1)
        left = truncate_to_width(left_text, available_left, "")
        spacing = max(0, width - visible_width(left) - visible_width(right_text))

        # Build hint lines - changes based on state (all branches truncate to width)
        if self._state["confirmingDeletePath"] is not None:
            confirm_hint = f"Delete session? {key_hint('tui.select.confirm', 'confirm')} · {key_hint('tui.select.cancel', 'cancel')}"
            hint_line1 = theme.fg("error", truncate_to_width(confirm_hint, width, "…"))
            hint_line2 = ""
        elif self.statusMessage is not None:
            color = "error" if self.statusMessage.get("type") == "error" else "accent"
            hint_line1 = theme.fg(
                color, truncate_to_width(self.statusMessage["message"], width, "…")
            )
            hint_line2 = ""
        else:
            path_state = "(on)" if self._state["show_path"] else "(off)"
            sep = theme.fg("muted", " · ")
            hint1 = (
                key_hint("tui.input.tab", "scope")
                + sep
                + theme.fg("muted", 're:<pattern> regex · "phrase" exact')
            )
            hint2_parts = [
                key_hint("app.session.toggleSort", "sort"),
                key_hint("app.session.toggleNamedFilter", "named"),
                key_hint("app.session.delete", "delete"),
                key_hint("app.session.togglePath", f"path {path_state}"),
            ]
            if self._state["show_rename_hint"]:
                hint2_parts.append(key_hint("app.session.rename", "rename"))
            hint2 = sep.join(hint2_parts)
            hint_line1 = truncate_to_width(hint1, width, "…")
            hint_line2 = truncate_to_width(hint2, width, "…")

        return [f"{left}{' ' * spacing}{right_text}", hint_line1, hint_line2]


class SessionTreeNode:
    """A session tree node for hierarchical display."""

    session: SessionInfo
    children: list[SessionTreeNode]
    latest_activity: int

    def __init__(
        self,
        session: SessionInfo,
        children: list[SessionTreeNode] | None = None,
        latest_activity: int = 0,
    ) -> None:
        self.session = session
        self.children = children if children is not None else []
        self.latest_activity = latest_activity


class FlatSessionNode:
    """Flattened node for display with tree structure info."""

    session: SessionInfo
    depth: int
    is_last: bool
    # For each ancestor level, whether there are more siblings after it
    ancestor_continues: list[bool]

    def __init__(
        self,
        session: SessionInfo,
        depth: int,
        is_last: bool,
        ancestor_continues: list[bool],
    ) -> None:
        self.session = session
        self.depth = depth
        self.is_last = is_last
        self.ancestor_continues = ancestor_continues


def build_session_tree(sessions: list[SessionInfo]) -> list[SessionTreeNode]:
    """Build a tree structure from sessions based on parentSessionPath.

    Returns root nodes sorted by modified date (descending).
    """
    by_path: dict[str, SessionTreeNode] = {}

    for session in sessions:
        session_path = session.get("path") or ""
        session_path = canonicalize_path(session_path) or session_path
        by_path[session_path] = SessionTreeNode(
            session=session,
            children=[],
            latest_activity=int(session["modified"].timestamp() * 1000),
        )

    roots: list[SessionTreeNode] = []

    for session in sessions:
        session_path = session.get("path") or ""
        session_path = canonicalize_path(session_path) or session_path
        node = by_path[session_path]
        parent_path = canonicalize_path(session.get("parentSessionPath"))

        if parent_path and parent_path in by_path:
            by_path[parent_path].children.append(node)
        else:
            roots.append(node)

    def update_latest_activity(node: SessionTreeNode) -> int:
        latest_activity = int(node.session["modified"].timestamp() * 1000)
        for child in node.children:
            latest_activity = max(latest_activity, update_latest_activity(child))
        node.latest_activity = latest_activity
        return latest_activity

    for root in roots:
        update_latest_activity(root)

    # Sort children and roots by latest activity in each subtree (descending)
    def sort_nodes(nodes: list[SessionTreeNode]) -> None:
        nodes.sort(key=lambda a: a.latest_activity, reverse=True)
        for node in nodes:
            sort_nodes(node.children)

    sort_nodes(roots)

    return roots


def flatten_session_tree(roots: list[SessionTreeNode]) -> list[FlatSessionNode]:
    """Flatten tree into display list with tree structure metadata."""
    result: list[FlatSessionNode] = []

    def walk(
        node: SessionTreeNode,
        depth: int,
        ancestor_continues: list[bool],
        is_last: bool,
    ) -> None:
        result.append(
            FlatSessionNode(
                session=node.session,
                depth=depth,
                is_last=is_last,
                ancestor_continues=ancestor_continues,
            )
        )

        for i, child in enumerate(node.children):
            child_is_last = i == len(node.children) - 1
            # Only show continuation line for non-root ancestors
            continues = not is_last if depth > 0 else False
            walk(child, depth + 1, [*ancestor_continues, continues], child_is_last)

    for i, root in enumerate(roots):
        walk(root, 0, [], i == len(roots) - 1)

    return result


class SessionList(Component, Focusable):
    """Custom session list component with multi-line items and search."""

    def __init__(
        self,
        sessions: list[SessionInfo],
        show_cwd: bool,
        sort_mode: SortMode,
        name_filter: NameFilter,
        keybindings: KeybindingsManager,
        current_session_file_path: str | None = None,
    ) -> None:
        self.focused = False
        self.allSessions = sessions
        self.filteredSessions: list[FlatSessionNode] = []
        self.selected_index: int = 0
        self.search_input = Input()
        self.show_cwd = show_cwd
        self.sort_mode = sort_mode
        self.name_filter = name_filter
        self.keybindings = keybindings
        self.show_path = False
        self.confirmingDeletePath: str | None = None
        self.currentSessionCanonicalPath = canonicalize_path(current_session_file_path)
        self._callbacks: dict[str, Callable[..., Any] | None] = {}
        self.max_visible: int = 10  # Max sessions visible (one line each)
        self.filter_sessions("")

        # Handle Enter in search input - select current item
        self.search_input.set_on_submit(self._on_search_submit)

    def _emit(self, name: str, *args: Any) -> Any:
        callback = self._callbacks.get(name)
        return callback(*args) if callback is not None else None

    def set_on_select(self, callback: Callable[[str], Any] | None) -> None:
        self._callbacks["select"] = callback

    def set_on_cancel(self, callback: Callable[[], None] | None) -> None:
        self._callbacks["cancel"] = callback

    def set_on_exit(self, callback: Callable[[], None]) -> None:
        self._callbacks["exit"] = callback

    def set_on_toggle_scope(self, callback: Callable[[], None] | None) -> None:
        self._callbacks["toggle_scope"] = callback

    def set_on_toggle_sort(self, callback: Callable[[], None] | None) -> None:
        self._callbacks["toggle_sort"] = callback

    def set_on_toggle_name_filter(self, callback: Callable[[], None] | None) -> None:
        self._callbacks["toggle_name_filter"] = callback

    def set_on_toggle_path(self, callback: Callable[[bool], None] | None) -> None:
        self._callbacks["toggle_path"] = callback

    def set_on_delete_confirmation_change(
        self, callback: Callable[[str | None], None] | None
    ) -> None:
        self._callbacks["delete_confirmation_change"] = callback

    def set_on_delete_session(self, callback: Callable[[str], object] | None) -> None:
        self._callbacks["delete_session"] = callback

    def set_on_rename_session(self, callback: Callable[[str], None] | None) -> None:
        self._callbacks["rename_session"] = callback

    def set_on_error(self, callback: Callable[[str], None] | None) -> None:
        self._callbacks["error"] = callback

    def _on_search_submit(self, _value: str = "") -> None:
        if self.filteredSessions[self.selected_index]:
            selected = self.filteredSessions[self.selected_index]
            self._emit("select", selected.session["path"])

    def get_selected_session_path(self) -> str | None:
        selected = (
            self.filteredSessions[self.selected_index]
            if self.filteredSessions
            else None
        )
        return selected.session["path"] if selected is not None else None

    def set_sort_mode(self, sort_mode: SortMode) -> None:
        self.sort_mode = sort_mode
        self.filter_sessions(self.search_input.get_value())

    def set_name_filter(self, name_filter: NameFilter) -> None:
        self.name_filter = name_filter
        self.filter_sessions(self.search_input.get_value())

    def set_sessions(self, sessions: list[SessionInfo], show_cwd: bool) -> None:
        self.allSessions = sessions
        self.show_cwd = show_cwd
        self.filter_sessions(self.search_input.get_value())

    def filter_sessions(self, query: str) -> None:
        trimmed = query.strip()
        name_filtered = (
            self.allSessions
            if self.name_filter == "all"
            else [session for session in self.allSessions if has_session_name(session)]
        )

        if self.sort_mode == "threaded" and not trimmed:
            # Threaded mode without search: show tree structure
            roots = build_session_tree(name_filtered)
            self.filteredSessions = flatten_session_tree(roots)
        else:
            # Other modes or with search: flat list
            filtered = filter_and_sort_sessions(
                name_filtered, query, self.sort_mode, "all"
            )
            self.filteredSessions = [
                FlatSessionNode(
                    session=session, depth=0, is_last=True, ancestor_continues=[]
                )
                for session in filtered
            ]
        self.selected_index = min(
            self.selected_index, max(0, len(self.filteredSessions) - 1)
        )

    def set_confirming_delete_path(self, path: str | None) -> None:
        self.confirmingDeletePath = path
        self._emit("delete_confirmation_change", path)

    def start_delete_confirmation_for_selected_session(self) -> None:
        selected = (
            self.filteredSessions[self.selected_index]
            if self.filteredSessions
            else None
        )
        if selected is None:
            return

        # Prevent deleting current session
        if self.is_current_session_path(selected.session["path"]):
            self._emit("error", "Cannot delete the currently active session")
            return

        self.set_confirming_delete_path(selected.session["path"])

    def is_current_session_path(self, path: str) -> bool:
        if not self.currentSessionCanonicalPath:
            return False
        return (canonicalize_path(path) or path) == self.currentSessionCanonicalPath

    def invalidate(self) -> None:
        pass

    def render(self, width: int) -> list[str]:
        lines: list[str] = []

        # Render search input
        lines.extend(self.search_input.render(width))
        lines.append("")  # Blank line after search

        if len(self.filteredSessions) == 0:
            if self.name_filter == "named":
                toggle_key = key_text("app.session.toggleNamedFilter")
                if self.show_cwd:
                    empty_message = (
                        f"  No named sessions found. Press {toggle_key} to show all."
                    )
                else:
                    empty_message = f"  No named sessions in current folder. Press {toggle_key} to show all, or Tab to view all."
            elif self.show_cwd:
                # "All" scope - no sessions anywhere that match filter
                empty_message = "  No sessions found"
            else:
                # "Current folder" scope - hint to try "all"
                empty_message = (
                    "  No sessions in current folder. Press Tab to view all."
                )
            lines.append(
                theme.fg("muted", truncate_to_width(empty_message, width, "…"))
            )
            return lines

        # Calculate visible range with scrolling
        start_index = max(
            0,
            min(
                self.selected_index - self.max_visible // 2,
                len(self.filteredSessions) - self.max_visible,
            ),
        )
        end_index = min(start_index + self.max_visible, len(self.filteredSessions))

        # Render visible sessions (one line each with tree structure)
        for i in range(start_index, end_index):
            node = self.filteredSessions[i]
            session = node.session
            is_selected = i == self.selected_index
            is_confirming_delete = session["path"] == self.confirmingDeletePath
            is_current = self.is_current_session_path(session["path"])

            # Build tree prefix
            prefix = self.build_tree_prefix(node)

            # Session display text (name or first message)
            has_name = bool(session.get("name"))
            display_text = session.get("name") or session.get("firstMessage") or ""
            normalized_message = _CONTROL_CHARS.sub(" ", display_text).strip()

            # Right side: message count and age
            age = format_session_date(session["modified"])
            msg_count = str(session["messageCount"])
            right_part = f"{msg_count} {age}"
            cwd = session.get("cwd")
            if self.show_cwd and cwd:
                right_part = f"{shorten_path(cwd)} {right_part}"
            path = session.get("path")
            if self.show_path and path:
                right_part = f"{shorten_path(path)} {right_part}"

            # Cursor
            cursor = theme.fg("accent", "› ") if is_selected else "  "

            # Calculate available width for message
            prefix_width = visible_width(prefix)
            right_width = visible_width(right_part) + 2  # +2 for spacing
            available_for_msg = width - 2 - prefix_width - right_width  # -2 for cursor

            truncated_msg = truncate_to_width(
                normalized_message, max(10, available_for_msg), "…"
            )

            # Style message
            message_color: Literal["error", "warning", "accent"] | None = None
            if is_confirming_delete:
                message_color = "error"
            elif is_current:
                message_color = "accent"
            elif has_name:
                message_color = "warning"
            styled_msg = (
                theme.fg(message_color, truncated_msg)
                if message_color
                else truncated_msg
            )
            if is_selected:
                styled_msg = theme.bold(styled_msg)

            # Build line
            left_part = cursor + theme.fg("dim", prefix) + styled_msg
            left_width = visible_width(left_part)
            spacing = max(1, width - left_width - visible_width(right_part))
            styled_right = theme.fg(
                "error" if is_confirming_delete else "dim", right_part
            )

            line = left_part + " " * spacing + styled_right
            if is_selected:
                line = theme.bg("selectedBg", line)
            lines.append(truncate_to_width(line, width))

        # Add scroll indicator if needed
        if start_index > 0 or end_index < len(self.filteredSessions):
            scroll_text = f"  ({self.selected_index + 1}/{len(self.filteredSessions)})"
            lines.append(theme.fg("muted", truncate_to_width(scroll_text, width, "")))

        return lines

    def build_tree_prefix(self, node: FlatSessionNode) -> str:
        if node.depth == 0:
            return ""

        parts = "".join(
            "│  " if continues else "   " for continues in node.ancestor_continues
        )
        branch = "└─ " if node.is_last else "├─ "
        return parts + branch

    def handle_input(self, key_data: str) -> None:
        kb = get_keybindings()

        # Handle delete confirmation state first - intercept all keys
        if self.confirmingDeletePath is not None:
            if kb.matches(key_data, "tui.select.confirm"):
                path_to_delete = self.confirmingDeletePath
                self.set_confirming_delete_path(None)
                self._run(self._emit("delete_session", path_to_delete))
                return
            if kb.matches(key_data, "tui.select.cancel"):
                self.set_confirming_delete_path(None)
                return
            # Ignore all other keys while confirming
            return

        if kb.matches(key_data, "tui.input.tab"):
            self._emit("toggle_scope")
            return

        if kb.matches(key_data, "app.session.toggleSort"):
            self._emit("toggle_sort")
            return

        if self.keybindings.matches(key_data, "app.session.toggleNamedFilter"):
            self._emit("toggle_name_filter")
            return

        # Ctrl+P: toggle path display
        if kb.matches(key_data, "app.session.togglePath"):
            self.show_path = not self.show_path
            self._emit("toggle_path", self.show_path)
            return

        # Ctrl+D: initiate delete confirmation (useful on terminals that don't distinguish Ctrl+Backspace from Backspace)
        if kb.matches(key_data, "app.session.delete"):
            self.start_delete_confirmation_for_selected_session()
            return

        # Rename selected session
        if kb.matches(key_data, "app.session.rename"):
            selected = (
                self.filteredSessions[self.selected_index]
                if self.filteredSessions
                else None
            )
            if selected is not None:
                self._emit("rename_session", selected.session["path"])
            return

        # Ctrl+Backspace: non-invasive convenience alias for delete
        # Only triggers deletion when the query is empty; otherwise it is forwarded to the input
        if kb.matches(key_data, "app.session.deleteNoninvasive"):
            if len(self.search_input.get_value()) > 0:
                self.search_input.handle_input(key_data)
                self.filter_sessions(self.search_input.get_value())
                return

            self.start_delete_confirmation_for_selected_session()
            return

        # Up arrow
        if kb.matches(key_data, "tui.select.up"):
            self.selected_index = max(0, self.selected_index - 1)
        # Down arrow
        elif kb.matches(key_data, "tui.select.down"):
            self.selected_index = min(
                len(self.filteredSessions) - 1, self.selected_index + 1
            )
        # Page up - jump up by maxVisible items
        elif kb.matches(key_data, "tui.select.pageUp"):
            self.selected_index = max(0, self.selected_index - self.max_visible)
        # Page down - jump down by maxVisible items
        elif kb.matches(key_data, "tui.select.pageDown"):
            self.selected_index = min(
                len(self.filteredSessions) - 1, self.selected_index + self.max_visible
            )
        # Enter
        elif kb.matches(key_data, "tui.select.confirm"):
            selected = (
                self.filteredSessions[self.selected_index]
                if self.filteredSessions
                else None
            )
            if selected is not None:
                self._emit("select", selected.session["path"])
        # Escape - cancel
        elif kb.matches(key_data, "tui.select.cancel"):
            self._emit("cancel")
        # Pass everything else to search input
        else:
            self.search_input.handle_input(key_data)
            self.filter_sessions(self.search_input.get_value())

    @staticmethod
    def _run(result: object) -> None:
        if asyncio.iscoroutine(result):
            SessionList._schedule(result)

    @staticmethod
    def _schedule(coro: Coroutine[object, object, object]) -> None:
        start_background(coro)


SessionsLoader = Callable[..., Awaitable[list[SessionInfo]]]


def visible_sessions(sessions: list[SessionInfo]) -> list[SessionInfo]:
    """只保留用户可见会话：``parentSessionKind`` 非空的是内部子会话，不列出。

    空 kind（fork 分支与旧数据）照常显示；内部子会话只能从创建它的宿主入口进入。
    """
    return [session for session in sessions if not session.get("parentSessionKind")]


def _child_session_paths(session_path: str) -> list[str]:
    """返回同目录中把 ``session_path`` 记为父会话的内部子会话文件。

    fork 分支同样写 ``parentSession``，但 kind 为空，因此不参与级联删除。
    """
    directory = os.path.dirname(session_path)
    resolved_parent = os.path.realpath(session_path)
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    children: list[str] = []
    for name in names:
        if not name.endswith(".jsonl"):
            continue
        candidate = os.path.join(directory, name)
        header = read_session_header(candidate)
        if header is None or not header.get("parentSessionKind"):
            continue
        parent_session = header.get("parentSession")
        if (
            isinstance(parent_session, str)
            and os.path.realpath(parent_session) == resolved_parent
        ):
            children.append(candidate)
    return children


async def delete_session_file(
    session_path: str,
) -> dict[str, object]:
    """删除会话文件：先递归删除它的内部子会话，再删自己。

    优先用 ``trash`` CLI，失败时回退到 ``unlink``。任一子会话删除失败即中止，
    避免留下指向已删除父会话的孤儿文件。
    """
    return await _delete_session_tree(session_path, set())


async def _delete_session_tree(
    session_path: str, visited: set[str]
) -> dict[str, object]:
    """递归删除一棵会话树的内部实现；``visited`` 防止损坏的父指针形成环。"""
    resolved = os.path.realpath(session_path)
    if resolved in visited:
        return {"ok": True, "method": "skip"}
    visited.add(resolved)

    for child_path in _child_session_paths(session_path):
        child_result = await _delete_session_tree(child_path, visited)
        if not child_result["ok"]:
            return child_result

    # Try `trash` first (if installed)
    trash_args = (
        ["--", session_path] if session_path.startswith("-") else [session_path]
    )

    trash_result: subprocess.CompletedProcess[str] | None = None
    trash_error: str | None = None
    try:
        trash_result = cast(
            "subprocess.CompletedProcess[str]",
            await asyncio.to_thread(
                subprocess.run,
                ["trash", *trash_args],
                capture_output=True,
                text=True,
                check=False,
            ),
        )
    except FileNotFoundError as err:
        trash_error = str(err)

    def get_trash_error_hint() -> str | None:
        parts: list[str] = []
        if trash_error:
            parts.append(trash_error)
        if trash_result is not None:
            stderr = (trash_result.stderr or "").strip()
            if stderr:
                parts.append(stderr.split("\n")[0] or stderr)
        if not parts:
            return None
        return f"trash: {' · '.join(parts)[:200]}"

    # If trash reports success, or the file is gone afterwards, treat it as successful
    if (
        trash_result is not None and trash_result.returncode == 0
    ) or not os.path.exists(session_path):
        return {"ok": True, "method": "trash"}

    # Fallback to permanent deletion
    try:
        os.unlink(session_path)
        return {"ok": True, "method": "unlink"}
    except OSError as err:
        unlink_error = str(err)
        trash_error_hint = get_trash_error_hint()
        error = (
            f"{unlink_error} ({trash_error_hint})" if trash_error_hint else unlink_error
        )
        return {"ok": False, "method": "unlink", "error": error}


class SessionSelectorComponent(Container, Focusable):
    """Component that renders a session selector."""

    def __init__(
        self,
        current_sessions_loader: SessionsLoader,
        all_sessions_loader: SessionsLoader,
        on_select: Callable[[str], Any],
        on_cancel: Callable[[], None],
        on_exit: Callable[[], None],
        request_render: Callable[[], None],
        options: dict[str, object] | None = None,
        current_session_file_path: str | None = None,
    ) -> None:
        super().__init__()

        self.focused = False
        self.canRename = True
        configured_keybindings = options.get("keybindings") if options else None
        self.keybindings = (
            cast("KeybindingsManager", configured_keybindings)
            if configured_keybindings is not None
            else KeybindingsManager.create()
        )
        self.scope: SessionScope = "current"
        self.sort_mode: SortMode = "threaded"
        self.name_filter: NameFilter = "all"
        self.currentSessions: list[SessionInfo] | None = None
        self.allSessions: list[SessionInfo] | None = None
        self.current_sessions_loader = current_sessions_loader
        self.all_sessions_loader = all_sessions_loader
        self.request_render = request_render
        self.rename_session = cast(
            "Callable[[str, str], Awaitable[None]] | None",
            options.get("renameSession") if options else None,
        )
        self.currentLoading = False
        self.allLoading = False
        self.allLoadSeq = 0

        self.mode: Literal["list", "rename"] = "list"
        self.renameInput = Input()
        self.renameTargetPath: str | None = None

        self.header = SessionSelectorHeader(
            self.scope, self.sort_mode, self.name_filter, self.request_render
        )
        self.canRename = self.rename_session is not None
        show_rename_hint = (
            options.get("showRenameHint")
            if options and options.get("showRenameHint") is not None
            else self.canRename
        )
        self.header.set_show_rename_hint(bool(show_rename_hint))

        # Create session list (starts empty, will be populated after load)
        self._state: dict[str, Any] = {
            "session_list": SessionList(
                [],
                False,
                self.sort_mode,
                self.name_filter,
                self.keybindings,
                current_session_file_path,
            )
        }

        self.build_base_layout(self._state["session_list"])

        self.renameInput.set_on_submit(self._on_rename_submit)

        # Ensure header status timeouts are cleared when leaving the selector
        def clear_status_message() -> None:
            self.header.set_status_message(None)

        def select_handler(session_path: str) -> None:
            clear_status_message()
            on_select(session_path)

        def cancel_handler() -> None:
            clear_status_message()
            on_cancel()

        def exit_handler() -> None:
            clear_status_message()
            on_exit()

        self._state["session_list"].set_on_select(select_handler)
        self._state["session_list"].set_on_cancel(cancel_handler)
        self._state["session_list"].set_on_exit(exit_handler)
        self._state["session_list"].set_on_toggle_scope(self.toggle_scope)
        self._state["session_list"].set_on_toggle_sort(self.toggle_sort_mode)
        self._state["session_list"].set_on_toggle_name_filter(self.toggle_name_filter)
        self._state["session_list"].set_on_rename_session(self._on_rename_requested)

        # Sync list events to header
        def toggle_path(show_path: bool) -> None:
            self.header.set_show_path(show_path)
            self.request_render()

        def delete_confirmation_change(path: str | None) -> None:
            self.header.set_confirming_delete_path(path)
            self.request_render()

        def error_handler(msg: str) -> None:
            self.header.set_status_message({"type": "error", "message": msg}, 3000)
            self.request_render()

        self._state["session_list"].set_on_toggle_path(toggle_path)
        self._state["session_list"].set_on_delete_confirmation_change(
            delete_confirmation_change
        )
        self._state["session_list"].set_on_error(error_handler)

        # Handle session deletion
        self._state["session_list"].set_on_delete_session(self.delete_session)

        # Start loading current sessions immediately
        self.load_current_sessions()

    def _on_rename_submit(self, value: str) -> None:
        start_background(self.confirm_rename(value))

    def _on_rename_requested(self, session_path: str) -> None:
        rename_session = self.rename_session
        if not rename_session:
            return
        if self.scope == "current" and self.currentLoading:
            return
        if self.scope == "all" and self.allLoading:
            return

        sessions = (
            (self.allSessions or [])
            if self.scope == "all"
            else (self.currentSessions or [])
        )
        session = next((s for s in sessions if s["path"] == session_path), None)
        self.enter_rename_mode(session_path, session.get("name") if session else None)

    async def delete_session(self, session_path: str) -> None:
        result = await delete_session_file(session_path)

        if result["ok"]:
            if self.currentSessions is not None:
                self.currentSessions = [
                    s for s in self.currentSessions if s["path"] != session_path
                ]
            if self.allSessions is not None:
                self.allSessions = [
                    s for s in self.allSessions if s["path"] != session_path
                ]

            sessions = (
                (self.allSessions or [])
                if self.scope == "all"
                else (self.currentSessions or [])
            )
            show_cwd = self.scope == "all"
            self._state["session_list"].set_sessions(sessions, show_cwd)

            msg = (
                "Session moved to trash"
                if result["method"] == "trash"
                else "Session deleted"
            )
            self.header.set_status_message({"type": "info", "message": msg}, 2000)
            await self.refresh_sessions_after_mutation()
        else:
            error_message = result.get("error") or "Unknown error"
            self.header.set_status_message(
                {"type": "error", "message": f"Failed to delete: {error_message}"}, 3000
            )

        self.request_render()

    def load_current_sessions(self) -> None:
        start_background(self.load_scope("current", "initial"))

    def enter_rename_mode(self, session_path: str, current_name: str | None) -> None:
        self.mode = "rename"
        self.renameTargetPath = session_path
        self.renameInput.set_value(current_name or "")
        self.renameInput.set_focused(True)

        panel = Container()
        panel.add_child(Text(theme.bold("Rename Session"), 1, 0))
        panel.add_child(Spacer(1))
        panel.add_child(self.renameInput)
        panel.add_child(Spacer(1))
        panel.add_child(
            Text(
                theme.fg(
                    "muted",
                    f"{key_text('tui.select.confirm')} to save · {key_text('tui.select.cancel')} to cancel",
                ),
                1,
                0,
            )
        )

        self.build_base_layout(panel, {"showHeader": False})
        self.request_render()

    def exit_rename_mode(self) -> None:
        self.mode = "list"
        self.renameTargetPath = None

        self.build_base_layout(self._state["session_list"])

        self.request_render()

    async def confirm_rename(self, value: str) -> None:
        next_name = value.strip()
        if not next_name:
            return
        target = self.renameTargetPath
        if not target:
            self.exit_rename_mode()
            return

        # Find current name for callback
        rename_session = self.rename_session
        if not rename_session:
            self.exit_rename_mode()
            return

        try:
            await rename_session(target, next_name)
            await self.refresh_sessions_after_mutation()
        finally:
            self.exit_rename_mode()

    def build_base_layout(
        self, content: Component, options: dict[str, object] | None = None
    ) -> None:
        self.clear()
        self.add_child(Spacer(1))
        self.add_child(DynamicBorder(lambda s: theme.fg("accent", s)))
        self.add_child(Spacer(1))
        show_header = options.get("showHeader", True) if options is not None else True
        if show_header:
            self.add_child(self.header)
            self.add_child(Spacer(1))
        self.add_child(content)
        self.add_child(Spacer(1))
        self.add_child(DynamicBorder(lambda s: theme.fg("accent", s)))

    async def load_scope(
        self,
        scope: SessionScope,
        reason: Literal["initial", "refresh", "toggle"],
    ) -> None:
        show_cwd = scope == "all"

        # Mark loading
        if scope == "current":
            self.currentLoading = True
        else:
            self.allLoading = True

        seq: int | None = None
        if scope == "all":
            self.allLoadSeq += 1
            seq = self.allLoadSeq
        self.header.set_scope(scope)
        self.header.set_loading(True)
        self.request_render()

        def on_progress(loaded: int, total: int) -> None:
            if scope != self.scope:
                return
            if seq is not None and seq != self.allLoadSeq:
                return
            self.header.set_progress(loaded, total)
            self.request_render()

        try:
            sessions = visible_sessions(
                await (
                    self.current_sessions_loader(on_progress)
                    if scope == "current"
                    else self.all_sessions_loader(on_progress)
                )
            )

            if scope == "current":
                self.currentSessions = sessions
                self.currentLoading = False
            else:
                self.allSessions = sessions
                self.allLoading = False

            if scope != self.scope:
                return
            if seq is not None and seq != self.allLoadSeq:
                return

            self.header.set_loading(False)
            self._state["session_list"].set_sessions(sessions, show_cwd)
            self.request_render()
        except Exception as err:  # noqa: BLE001 - parity with the TS catch
            if scope == "current":
                self.currentLoading = False
            else:
                self.allLoading = False

            if scope != self.scope:
                return
            if seq is not None and seq != self.allLoadSeq:
                return

            message = str(err)
            self.header.set_loading(False)
            self.header.set_status_message(
                {"type": "error", "message": f"Failed to load sessions: {message}"},
                4000,
            )

            if reason == "initial":
                self._state["session_list"].set_sessions([], show_cwd)
            self.request_render()

    def toggle_sort_mode(self) -> None:
        # Cycle: threaded -> recent -> relevance -> threaded
        self.sort_mode = (
            "recent"
            if self.sort_mode == "threaded"
            else ("relevance" if self.sort_mode == "recent" else "threaded")
        )
        self.header.set_sort_mode(self.sort_mode)
        self._state["session_list"].set_sort_mode(self.sort_mode)
        self.request_render()

    def toggle_name_filter(self) -> None:
        self.name_filter = "named" if self.name_filter == "all" else "all"
        self.header.set_name_filter(self.name_filter)
        self._state["session_list"].set_name_filter(self.name_filter)
        self.request_render()

    async def refresh_sessions_after_mutation(self) -> None:
        await self.load_scope(self.scope, "refresh")

    def toggle_scope(self) -> None:
        if self.scope == "current":
            self.scope = "all"
            self.header.set_scope(self.scope)

            if self.allSessions is not None:
                self.header.set_loading(False)
                self._state["session_list"].set_sessions(self.allSessions, True)
                self.request_render()
                return

            if not self.allLoading:
                start_background(self.load_scope("all", "toggle"))
            return

        self.scope = "current"
        self.header.set_scope(self.scope)
        self.header.set_loading(self.currentLoading)
        self._state["session_list"].set_sessions(self.currentSessions or [], False)
        self.request_render()

    def get_session_list(self) -> SessionList:
        return cast("SessionList", self._state["session_list"])

    def handle_input(self, data: str) -> None:
        if self.mode == "rename":
            kb = get_keybindings()
            if kb.matches(data, "tui.select.cancel"):
                self.exit_rename_mode()
                return
            self.renameInput.handle_input(data)
            return

        self._state["session_list"].handle_input(data)

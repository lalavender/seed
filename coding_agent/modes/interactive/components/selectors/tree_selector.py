"""会话树选择器组件。"""

import json
import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, TypedDict

from agent.harness.session import SessionTreeNode
from coding_agent.keybinding_hints import format_key_text, key_hint
from coding_agent.modes.interactive.components.messages.entry_renderers import (
    get_entry_renderer,
)
from coding_agent.theme import theme
from ui.tui import (
    Component,
    Container,
    Focusable,
    Input,
    Keybinding,
    Spacer,
    Text,
    get_keybindings,
    slice_by_column,
    truncate_to_width,
    visible_width,
    wrap_text_with_ansi,
)

from .....utils.text import RESET_ALL
from ..layout.dynamic_border import DynamicBorder


class GutterInfo:
    """Gutter info: position (displayIndent where connector was) and whether to show │."""

    position: int  # displayIndent level where the connector was shown
    show: bool  # True = show │, False = show spaces

    def __init__(self, position: int, show: bool) -> None:
        self.position = position
        self.show = show


@dataclass
class FlatNode:
    """Flattened tree node for navigation."""

    node: SessionTreeNode
    # Indentation level (each level = 3 chars)
    indent: int
    # Whether to show connector (├─ or └─) - True if parent has multiple children
    show_connector: bool
    # If showConnector, True = last sibling (└─), False = not last (├─)
    is_last: bool
    # Gutter info for each ancestor branch point
    gutters: list[GutterInfo]
    # True if this node is a root under a virtual branching root (multiple roots)
    is_virtual_root_child: bool


@dataclass
class HorizontalViewportRow:
    gutter: str
    body: str
    anchor_col: int
    body_width: int
    is_selected: bool


TREE_GUTTER_WIDTH = 2
MIN_VISIBLE_ANCHOR_CONTENT_WIDTH = 4
MAX_VISIBLE_ANCHOR_CONTENT_WIDTH = 20
MIN_ANCHOR_CONTEXT_WIDTH = 2
MAX_ANCHOR_CONTEXT_WIDTH = 12


def render_horizontal_viewport(
    rows: list[HorizontalViewportRow], width: int
) -> list[str]:
    """Render tree rows into a horizontally clipped viewport.

    The tree gutter is always kept visible. The row bodies are shifted left only
    when the selected row's anchor (the start of its entry text after tree
    indentation/markers) would otherwise be too far right to see useful content.
    """
    viewport_width = max(0, width - TREE_GUTTER_WIDTH)
    max_body_width = max((row.body_width for row in rows), default=0)
    max_horizontal_scroll = max(0, max_body_width - viewport_width)
    selected_row = next((row for row in rows if row.is_selected), None)

    # Only pan horizontally when needed to keep enough selected-row content visible after its anchor.
    horizontal_scroll = 0
    if selected_row is not None and max_horizontal_scroll > 0:
        min_visible_anchor_content_width = min(
            MAX_VISIBLE_ANCHOR_CONTENT_WIDTH,
            max(MIN_VISIBLE_ANCHOR_CONTENT_WIDTH, viewport_width // 3),
        )
        if selected_row.anchor_col > viewport_width - min_visible_anchor_content_width:
            anchor_context_width = min(
                MAX_ANCHOR_CONTEXT_WIDTH,
                max(MIN_ANCHOR_CONTEXT_WIDTH, viewport_width // 4),
            )
            horizontal_scroll = min(
                max_horizontal_scroll, selected_row.anchor_col - anchor_context_width
            )

    # Clip only the body; the fixed-width gutter remains visible as navigation context.
    lines: list[str] = []
    for row in rows:
        if horizontal_scroll > 0:
            line = f"{row.gutter}{slice_by_column(row.body, horizontal_scroll, viewport_width, True)}{RESET_ALL}"
        else:
            line = row.gutter + row.body
        lines.append(truncate_to_width(line, width, ""))
    return lines


FilterMode = Literal["default", "no-tools", "user-only", "labeled-only", "all"]


class ToolCallInfo(TypedDict):
    name: str
    arguments: dict[str, Any]


class TreeList(Component):
    """Tree list component with selection and ASCII art visualization."""

    def __init__(
        self,
        tree: list[SessionTreeNode],
        current_leaf_id: str | None,
        max_visible_lines: int,
        initial_selected_id: str | None = None,
        initial_filter_mode: FilterMode | None = None,
    ) -> None:
        self.flatNodes: list[FlatNode] = []
        self.filtered_nodes: list[FlatNode] = []
        self.selected_index = 0
        self.current_leaf_id = current_leaf_id
        self.max_visible_lines = max_visible_lines
        self.filterMode: FilterMode = initial_filter_mode or "default"
        self.searchQuery = ""
        self.toolCallMap: dict[str, ToolCallInfo] = {}
        self.multiple_roots = False
        self.showLabelTimestamps = False
        self.activePathIds: set[str] = set()
        self.visibleParentMap: dict[str, str | None] = {}
        self.visibleChildrenMap: dict[str | None, list[str]] = {}
        self.lastSelectedId: str | None = None
        self.foldedNodes: set[str] = set()
        self._callbacks: dict[str, Callable[..., Any] | None] = {}

        self.multiple_roots = len(tree) > 1
        self.flatNodes = self.flatten_tree(tree)
        self.build_active_path()
        self.apply_filter()

        # Start with initialSelectedId if provided, otherwise current leaf
        target_id = (
            initial_selected_id if initial_selected_id is not None else current_leaf_id
        )
        self.selected_index = self.find_nearest_visible_index(target_id)
        self.lastSelectedId = (
            self.filtered_nodes[self.selected_index].node["entry"]["id"]
            if self.filtered_nodes
            else None
        )

    def _emit(self, name: str, *args: Any) -> Any:
        callback = self._callbacks.get(name)
        return callback(*args) if callback is not None else None

    def set_on_select(self, callback: Callable[[str], Any] | None) -> None:
        self._callbacks["select"] = callback

    def set_on_cancel(self, callback: Callable[[], None] | None) -> None:
        self._callbacks["cancel"] = callback

    def set_on_label_edit(
        self, callback: Callable[[str, str | None], None] | None
    ) -> None:
        self._callbacks["label_edit"] = callback

    def find_nearest_visible_index(self, entry_id: str | None) -> int:
        """Find the index of the nearest visible entry, walking up the parent chain if needed.

        Returns the index in filteredNodes, or the last index as fallback.
        """
        if len(self.filtered_nodes) == 0:
            return 0

        # Build a map for parent lookup
        entry_map: dict[str, FlatNode] = {
            flat_node.node["entry"]["id"]: flat_node for flat_node in self.flatNodes
        }

        # Build a map of visible entry IDs to their indices in filteredNodes
        visible_id_to_index = {
            node.node["entry"]["id"]: i for i, node in enumerate(self.filtered_nodes)
        }

        # Walk from entryId up to root, looking for a visible entry
        current_id = entry_id
        while current_id is not None:
            index = visible_id_to_index.get(current_id)
            if index is not None:
                return index
            node = entry_map.get(current_id)
            if node is None:
                break
            current_id = node.node["entry"].get("parentId")

        # Fallback: last visible entry
        return len(self.filtered_nodes) - 1

    def build_active_path(self) -> None:
        """Build the set of entry IDs on the path from root to current leaf."""
        self.activePathIds.clear()
        if not self.current_leaf_id:
            return

        # Build a map of id -> entry for parent lookup
        entry_map: dict[str, FlatNode] = {
            flat_node.node["entry"]["id"]: flat_node for flat_node in self.flatNodes
        }

        # Walk from leaf to root
        current_id = self.current_leaf_id
        while current_id:
            self.activePathIds.add(current_id)
            node = entry_map.get(current_id)
            if node is None:
                break
            current_id = node.node["entry"].get("parentId")

    def flatten_tree(self, roots: list[SessionTreeNode]) -> list[FlatNode]:
        result: list[FlatNode] = []
        self.toolCallMap.clear()

        # Indentation rules:
        # - At indent 0: stay at 0 unless parent has >1 children (then +1)
        # - At indent 1: children always go to indent 2 (visual grouping of subtree)
        # - At indent 2+: stay flat for single-child chains, +1 only if parent branches

        # Stack items: (node, indent, justBranched, showConnector, isLast, gutters, isVirtualRootChild)
        stack: list[
            tuple[SessionTreeNode, int, bool, bool, bool, list[GutterInfo], bool]
        ] = []

        # Determine which subtrees contain the active leaf (to sort current branch first)
        # Use iterative post-order traversal to avoid stack overflow
        contains_active: dict[str, bool] = {}
        leaf_id = self.current_leaf_id
        # Build list in pre-order, then process in reverse for post-order effect
        all_nodes: list[SessionTreeNode] = []
        pre_order_stack: list[SessionTreeNode] = list(roots)
        while len(pre_order_stack) > 0:
            node = pre_order_stack.pop()
            all_nodes.append(node)
            # Push children in reverse so they're processed left-to-right
            for i in range(len(node["children"]) - 1, -1, -1):
                pre_order_stack.append(node["children"][i])
        # Process in reverse (post-order): children before parents
        for i in range(len(all_nodes) - 1, -1, -1):
            node = all_nodes[i]
            has = leaf_id is not None and node["entry"]["id"] == leaf_id
            for child in node["children"]:
                if contains_active.get(child["entry"]["id"]):
                    has = True
            contains_active[node["entry"]["id"]] = has

        # Add roots in reverse order, prioritizing the one containing the active leaf
        # If multiple roots, treat them as children of a virtual root that branches
        multiple_roots = len(roots) > 1
        ordered_roots = sorted(
            roots,
            key=lambda r: -int(bool(contains_active.get(r["entry"]["id"]))),
        )
        for i in range(len(ordered_roots) - 1, -1, -1):
            is_last = i == len(ordered_roots) - 1
            stack.append(
                (
                    ordered_roots[i],
                    1 if multiple_roots else 0,
                    multiple_roots,
                    multiple_roots,
                    is_last,
                    [],
                    multiple_roots,
                )
            )

        while len(stack) > 0:
            (
                node,
                indent,
                just_branched,
                show_connector,
                is_last,
                gutters,
                is_virtual_root_child,
            ) = stack.pop()

            # Extract tool calls from assistant messages for later lookup
            entry = node["entry"]
            if (
                entry.get("type") == "message"
                and entry.get("message", {}).get("role") == "assistant"
            ):
                content = entry["message"].get("content")
                if isinstance(content, list):
                    for block in content:
                        if (
                            isinstance(block, dict)
                            and "type" in block
                            and block.get("type") == "toolCall"
                        ):
                            self.toolCallMap[block.get("id")] = {
                                "name": block.get("name"),
                                "arguments": block.get("arguments"),
                            }

            result.append(
                FlatNode(
                    node=node,
                    indent=indent,
                    show_connector=show_connector,
                    is_last=is_last,
                    gutters=gutters,
                    is_virtual_root_child=is_virtual_root_child,
                )
            )

            children = node["children"]
            multiple_children = len(children) > 1

            # Order children so the branch containing the active leaf comes first
            prioritized: list[SessionTreeNode] = []
            rest: list[SessionTreeNode] = []
            for child in children:
                if contains_active.get(child["entry"]["id"]):
                    prioritized.append(child)
                else:
                    rest.append(child)
            ordered_children = [*prioritized, *rest]

            # Calculate child indent
            if multiple_children:
                # Parent branches: children get +1
                child_indent = indent + 1
            elif just_branched and indent > 0:
                # First generation after a branch: +1 for visual grouping
                child_indent = indent + 1
            else:
                # Single-child chain: stay flat
                child_indent = indent

            # Build gutters for children
            # If this node showed a connector, add a gutter entry for descendants
            # Only add gutter if connector is actually displayed (not suppressed for virtual root children)
            connector_displayed = show_connector and not is_virtual_root_child
            # When connector is displayed, add a gutter entry at the connector's position
            # Connector is at position (displayIndent - 1), so gutter should be there too
            current_display_indent = (
                max(0, indent - 1) if self.multiple_roots else indent
            )
            connector_position = max(0, current_display_indent - 1)
            child_gutters = (
                [*gutters, GutterInfo(connector_position, not is_last)]
                if connector_displayed
                else gutters
            )

            # Add children in reverse order
            for i in range(len(ordered_children) - 1, -1, -1):
                child_is_last = i == len(ordered_children) - 1
                stack.append(
                    (
                        ordered_children[i],
                        child_indent,
                        multiple_children,
                        multiple_children,
                        child_is_last,
                        child_gutters,
                        False,
                    )
                )

        return result

    def apply_filter(self) -> None:
        # Update lastSelectedId only when we have a valid selection (non-empty list)
        # This preserves the selection when switching through empty filter results
        if len(self.filtered_nodes) > 0:
            self.lastSelectedId = (
                self.filtered_nodes[self.selected_index].node["entry"]["id"]
                if self.filtered_nodes
                else self.lastSelectedId
            )

        search_tokens = [t for t in re.split(r"\s+", self.searchQuery.lower()) if t]

        filtered_nodes: list[FlatNode] = []
        for flat_node in self.flatNodes:
            entry = flat_node.node["entry"]
            is_current_leaf = entry.get("id") == self.current_leaf_id

            # Skip assistant messages with only tool calls (no text) unless error/aborted
            # Always show current leaf so active position is visible
            if (
                entry.get("type") == "message"
                and entry.get("message", {}).get("role") == "assistant"
                and not is_current_leaf
            ):
                msg = entry["message"]
                has_text = self.has_text_content(msg.get("content"))
                is_error_or_aborted = (
                    bool(msg.get("stopReason"))
                    and msg.get("stopReason") != "stop"
                    and msg.get("stopReason") != "toolUse"
                )
                # Only hide if no text AND not an error/aborted message
                if not has_text and not is_error_or_aborted:
                    continue

            # Apply filter mode
            passes_filter = True
            # Entry types hidden in default view (settings/bookkeeping)
            is_settings_entry = entry.get("type") in (
                "label",
                "custom",
                "model_change",
                "thinking_level_change",
                "session_info",
            )

            if self.filterMode == "user-only":
                # Just user messages
                passes_filter = (
                    entry.get("type") == "message"
                    and entry.get("message", {}).get("role") == "user"
                )
            elif self.filterMode == "no-tools":
                # Default minus tool results
                passes_filter = not is_settings_entry and not (
                    entry.get("type") == "message"
                    and entry.get("message", {}).get("role") == "toolResult"
                )
            elif self.filterMode == "labeled-only":
                # Just labeled entries
                passes_filter = flat_node.node.get("label") is not None
            elif self.filterMode == "all":
                # Show everything
                passes_filter = True
            else:
                # Default mode: hide settings/bookkeeping entries
                passes_filter = not is_settings_entry

            if not passes_filter:
                continue

            # Apply search filter
            if len(search_tokens) > 0:
                node_text = self.get_searchable_text(flat_node.node).lower()
                if not all(token in node_text for token in search_tokens):
                    continue

            filtered_nodes.append(flat_node)

        self.filtered_nodes = filtered_nodes

        # Filter out descendants of folded nodes.
        if len(self.foldedNodes) > 0:
            skip_set: set[str] = set()
            for flat_node in self.flatNodes:
                id = flat_node.node["entry"]["id"]
                parent_id = flat_node.node["entry"].get("parentId")
                if parent_id is not None and (
                    parent_id in self.foldedNodes or parent_id in skip_set
                ):
                    skip_set.add(id)
            self.filtered_nodes = [
                flat_node
                for flat_node in self.filtered_nodes
                if flat_node.node["entry"]["id"] not in skip_set
            ]

        # Recalculate visual structure (indent, connectors, gutters) based on visible tree
        self.recalculate_visual_structure()

        # Try to preserve cursor on the same node, or find nearest visible ancestor
        if self.lastSelectedId is not None:
            self.selected_index = self.find_nearest_visible_index(self.lastSelectedId)
        elif self.selected_index >= len(self.filtered_nodes):
            # Clamp index if out of bounds
            self.selected_index = max(0, len(self.filtered_nodes) - 1)

        # Update lastSelectedId to the actual selection (may have changed due to parent walk)
        if len(self.filtered_nodes) > 0:
            self.lastSelectedId = (
                self.filtered_nodes[self.selected_index].node["entry"]["id"]
                if self.filtered_nodes
                else self.lastSelectedId
            )

    def recalculate_visual_structure(self) -> None:
        """Recompute indentation/connectors for the filtered view.

        Filtering can hide intermediate entries; descendants attach to the nearest visible ancestor.
        Keep indentation semantics aligned with flattenTree() so single-child chains don't drift right.
        """
        if len(self.filtered_nodes) == 0:
            return

        visible_ids = {n.node["entry"]["id"] for n in self.filtered_nodes}

        # Build entry map for efficient parent lookup (using full tree)
        entry_map: dict[str, FlatNode] = {
            flat_node.node["entry"]["id"]: flat_node for flat_node in self.flatNodes
        }

        # Find nearest visible ancestor for a node
        def find_visible_ancestor(node_id: str) -> str | None:
            entry = entry_map.get(node_id)
            current_id = entry.node["entry"].get("parentId") if entry else None
            while current_id is not None:
                if current_id in visible_ids:
                    return current_id
                entry = entry_map.get(current_id)
                current_id = entry.node["entry"].get("parentId") if entry else None
            return None

        # Build visible tree structure:
        # - visibleParent: nodeId → nearest visible ancestor (or None for roots)
        # - visibleChildren: parentId → list of visible children (in filteredNodes order)
        visible_parent: dict[str, str | None] = {}
        visible_children: dict[str | None, list[str]] = {}
        visible_children[None] = []  # root-level nodes

        for flat_node in self.filtered_nodes:
            node_id = flat_node.node["entry"]["id"]
            ancestor_id = find_visible_ancestor(node_id)
            visible_parent[node_id] = ancestor_id

            if ancestor_id not in visible_children:
                visible_children[ancestor_id] = []
            visible_children[ancestor_id].append(node_id)

        # Update multipleRoots based on visible roots
        visible_root_ids = visible_children[None]
        self.multiple_roots = len(visible_root_ids) > 1

        # Build a map for quick lookup: nodeId → FlatNode
        filtered_node_map: dict[str, FlatNode] = {
            flat_node.node["entry"]["id"]: flat_node
            for flat_node in self.filtered_nodes
        }

        # DFS over the visible tree using flattenTree() indentation semantics
        # Stack items: [nodeId, indent, justBranched, showConnector, isLast, gutters, isVirtualRootChild]
        stack: list[tuple[str, int, bool, bool, bool, list[GutterInfo], bool]] = []

        # Add visible roots in reverse order (to process in forward order via stack)
        for i in range(len(visible_root_ids) - 1, -1, -1):
            is_last = i == len(visible_root_ids) - 1
            stack.append(
                (
                    visible_root_ids[i],
                    1 if self.multiple_roots else 0,
                    self.multiple_roots,
                    self.multiple_roots,
                    is_last,
                    [],
                    self.multiple_roots,
                )
            )

        while len(stack) > 0:
            (
                node_id,
                indent,
                just_branched,
                show_connector,
                is_last,
                gutters,
                is_virtual_root_child,
            ) = stack.pop()

            flat_node = filtered_node_map.get(node_id)
            if flat_node is None:
                continue

            # Update this node's visual properties
            flat_node.indent = indent
            flat_node.show_connector = show_connector
            flat_node.is_last = is_last
            flat_node.gutters = gutters
            flat_node.is_virtual_root_child = is_virtual_root_child

            # Get visible children of this node
            children = visible_children.get(node_id) or []
            multiple_children = len(children) > 1

            # Child indent follows flattenTree(): branch points (and first generation after a branch) shift +1
            if multiple_children or just_branched and indent > 0:
                child_indent = indent + 1
            else:
                child_indent = indent

            # Child gutters follow flattenTree() connector/gutter rules
            connector_displayed = show_connector and not is_virtual_root_child
            current_display_indent = (
                max(0, indent - 1) if self.multiple_roots else indent
            )
            connector_position = max(0, current_display_indent - 1)
            child_gutters = (
                [*gutters, GutterInfo(connector_position, not is_last)]
                if connector_displayed
                else gutters
            )

            # Add children in reverse order (to process in forward order via stack)
            for i in range(len(children) - 1, -1, -1):
                child_is_last = i == len(children) - 1
                stack.append(
                    (
                        children[i],
                        child_indent,
                        multiple_children,
                        multiple_children,
                        child_is_last,
                        child_gutters,
                        False,
                    )
                )

        # Store visible tree maps for ancestor/descendant lookups in navigation
        self.visibleParentMap = visible_parent
        self.visibleChildrenMap = visible_children

    def get_searchable_text(self, node: SessionTreeNode) -> str:
        """Get searchable text content from a node."""
        entry = node["entry"]
        parts: list[str] = []

        node_label = node.get("label")
        if node_label:
            parts.append(node_label)

        entry_type = entry.get("type")
        if entry_type == "message":
            msg = entry["message"]
            parts.append(msg["role"])
            if msg.get("content"):
                parts.append(self.extract_content(msg["content"]))
            if msg["role"] == "bashExecution" and msg.get("command"):
                parts.append(msg["command"])
        elif entry_type == "custom_message":
            parts.append(entry.get("customType", ""))
            content = entry.get("content")
            if isinstance(content, str):
                parts.append(content)
            else:
                parts.append(self.extract_content(content))
        elif entry_type == "compaction":
            parts.append("compaction")
        elif entry_type == "branch_summary":
            parts.append("branch summary")
            parts.append(entry.get("summary", ""))
        elif entry_type == "session_info":
            parts.append("title")
            if entry.get("name"):
                parts.append(entry["name"])
        elif entry_type == "model_change":
            parts.append("model")
            parts.append(entry.get("modelId", ""))
        elif entry_type == "thinking_level_change":
            parts.append("thinking")
            parts.append(entry.get("thinkingLevel", ""))
        elif entry_type == "custom":
            parts.append("custom")
            parts.append(entry.get("customType", ""))
        elif entry_type == "label":
            parts.append("label")
            parts.append(entry.get("label") or "")

        return " ".join(parts)

    def invalidate(self) -> None:
        pass

    def get_search_query(self) -> str:
        return self.searchQuery

    def get_selected_node(self) -> SessionTreeNode | None:
        return (
            self.filtered_nodes[self.selected_index].node
            if self.filtered_nodes
            else None
        )

    def update_node_label(
        self, entry_id: str, label: str | None, label_timestamp: str | None = None
    ) -> None:
        for flat_node in self.flatNodes:
            if flat_node.node["entry"]["id"] == entry_id:
                flat_node.node["label"] = label
                flat_node.node["labelTimestamp"] = (
                    (label_timestamp or datetime.now().astimezone().isoformat())
                    if label
                    else None
                )
                break

    def get_status_labels(self) -> str:
        labels = ""
        if self.filterMode == "no-tools":
            labels += " [no-tools]"
        elif self.filterMode == "user-only":
            labels += " [user]"
        elif self.filterMode == "labeled-only":
            labels += " [labeled]"
        elif self.filterMode == "all":
            labels += " [all]"
        if self.showLabelTimestamps:
            labels += " [+label time]"
        return labels

    def render(self, width: int) -> list[str]:
        lines: list[str] = []

        if len(self.filtered_nodes) == 0:
            lines.append(
                truncate_to_width(theme.fg("muted", "  No entries found"), width)
            )
            lines.append(
                truncate_to_width(
                    theme.fg("muted", f"  (0/0){self.get_status_labels()}"),
                    width,
                )
            )
            return lines

        start_index = max(
            0,
            min(
                self.selected_index - self.max_visible_lines // 2,
                len(self.filtered_nodes) - self.max_visible_lines,
            ),
        )
        end_index = min(start_index + self.max_visible_lines, len(self.filtered_nodes))

        rendered_rows: list[HorizontalViewportRow] = []
        for i in range(start_index, end_index):
            flat_node = self.filtered_nodes[i]
            entry = flat_node.node["entry"]
            is_selected = i == self.selected_index

            # Build line: cursor + prefix + path marker + label + content
            cursor = theme.fg("accent", "› ") if is_selected else "  "

            # If multiple roots, shift display (roots at 0, not 1)
            display_indent = (
                max(0, flat_node.indent - 1)
                if self.multiple_roots
                else flat_node.indent
            )

            # Build prefix with gutters at their correct positions
            # Each gutter has a position (displayIndent where its connector was shown)
            connector = (
                ("└─ " if flat_node.is_last else "├─ ")
                if flat_node.show_connector and not flat_node.is_virtual_root_child
                else ""
            )
            connector_position = display_indent - 1 if connector else -1

            # Build prefix char by char, placing gutters and connector at their positions
            total_chars = display_indent * 3
            prefix_chars: list[str] = []
            is_folded = entry["id"] in self.foldedNodes
            for char_index in range(total_chars):
                level = char_index // 3
                pos_in_level = char_index % 3

                # Check if there's a gutter at this level
                gutter = next(
                    (g for g in flat_node.gutters if g.position == level), None
                )
                if gutter is not None:
                    if pos_in_level == 0:
                        prefix_chars.append("│" if gutter.show else " ")
                    else:
                        prefix_chars.append(" ")
                elif connector and level == connector_position:
                    # Connector at this level, with fold indicator
                    if pos_in_level == 0:
                        prefix_chars.append("└" if flat_node.is_last else "├")
                    elif pos_in_level == 1:
                        foldable = self.is_foldable(entry["id"])
                        prefix_chars.append(
                            "⊞" if is_folded else ("⊟" if foldable else "─")
                        )
                    else:
                        prefix_chars.append(" ")
                else:
                    prefix_chars.append(" ")
            prefix = "".join(prefix_chars)

            # Fold marker for nodes without connectors (roots)
            shows_fold_in_connector = (
                flat_node.show_connector and not flat_node.is_virtual_root_child
            )
            fold_marker = (
                theme.fg("accent", "⊞ ")
                if is_folded and not shows_fold_in_connector
                else ""
            )

            # Active path marker - shown right before the entry text
            is_on_active_path = entry["id"] in self.activePathIds
            path_marker = theme.fg("accent", "• ") if is_on_active_path else ""

            node_label = flat_node.node.get("label")
            label = theme.fg("warning", f"[{node_label}] ") if node_label else ""
            node_label_timestamp = flat_node.node.get("labelTimestamp")
            label_timestamp = (
                theme.fg(
                    "muted",
                    f"{self.format_label_timestamp(node_label_timestamp)} ",
                )
                if self.showLabelTimestamps and node_label and node_label_timestamp
                else ""
            )
            content = self.get_entry_display_text(flat_node.node, is_selected)
            prefix_part = theme.fg("dim", prefix) + fold_marker + path_marker
            anchor_col = visible_width(prefix_part)
            gutter = cursor
            body = prefix_part + label + label_timestamp + content
            if is_selected:
                gutter = theme.bg("selectedBg", gutter)
                body = theme.bg("selectedBg", body)
            rendered_rows.append(
                HorizontalViewportRow(
                    gutter=gutter,
                    body=body,
                    anchor_col=anchor_col,
                    body_width=visible_width(body),
                    is_selected=is_selected,
                )
            )

        lines.extend(render_horizontal_viewport(rendered_rows, width))
        lines.append(
            truncate_to_width(
                theme.fg(
                    "muted",
                    f"  ({self.selected_index + 1}/{len(self.filtered_nodes)}){self.get_status_labels()}",
                ),
                width,
            )
        )

        return lines

    def get_entry_display_text(self, node: SessionTreeNode, is_selected: bool) -> str:
        entry = node["entry"]

        def normalize(s: str) -> str:
            return re.sub(r"[\n\t]", " ", s).strip()

        entry_type = entry.get("type")
        if entry_type in ("custom", "custom_message"):
            renderer = get_entry_renderer(str(entry.get("customType") or ""))
            if renderer is not None:
                rendered = renderer(entry)
                if isinstance(rendered, str):
                    return theme.fg(
                        "customMessageLabel",
                        f"[{entry.get('customType')}]: ",
                    ) + normalize(rendered)
        if entry_type == "message":
            msg = entry["message"]
            role = msg.get("role")
            if role == "user":
                content = normalize(self.extract_content(msg.get("content")))
                result = theme.fg("accent", "user: ") + content
            elif role == "assistant":
                text_content = normalize(self.extract_content(msg.get("content")))
                if text_content:
                    result = theme.fg("success", "assistant: ") + text_content
                elif msg.get("stopReason") == "aborted":
                    result = theme.fg("success", "assistant: ") + theme.fg(
                        "muted", "(aborted)"
                    )
                elif msg.get("errorMessage"):
                    err_msg = normalize(msg["errorMessage"])[:80]
                    result = theme.fg("success", "assistant: ") + theme.fg(
                        "error", err_msg
                    )
                else:
                    result = theme.fg("success", "assistant: ") + theme.fg(
                        "muted", "(no content)"
                    )
            elif role == "toolResult":
                tool_msg = msg
                tool_call = (
                    self.toolCallMap.get(tool_msg["toolCallId"])
                    if tool_msg.get("toolCallId")
                    else None
                )
                if tool_call is not None:
                    result = theme.fg(
                        "muted",
                        self.format_tool_call(
                            tool_call["name"], tool_call["arguments"]
                        ),
                    )
                else:
                    result = theme.fg(
                        "muted", f"[{tool_msg.get('toolName') or 'tool'}]"
                    )
            elif role == "bashExecution":
                result = theme.fg(
                    "dim", f"[bash]: {normalize(msg.get('command') or '')}"
                )
            else:
                result = theme.fg("dim", f"[{role}]")
        elif entry_type == "custom_message":
            content = entry.get("content")
            if isinstance(content, str):
                content_text = content
            else:
                content_text = "".join(
                    c.get("text", "")
                    for c in (content or [])
                    if c.get("type") == "text"
                )
            result = theme.fg(
                "customMessageLabel", f"[{entry.get('customType')}]: "
            ) + normalize(content_text)
        elif entry_type == "compaction":
            tokens = round(entry["tokensBefore"] / 1000)
            result = theme.fg("borderAccent", f"[compaction: {tokens}k tokens]")
        elif entry_type == "branch_summary":
            result = theme.fg("warning", "[branch summary]: ") + normalize(
                entry.get("summary", "")
            )
        elif entry_type == "model_change":
            result = theme.fg("dim", f"[model: {entry.get('modelId')}]")
        elif entry_type == "thinking_level_change":
            result = theme.fg("dim", f"[thinking: {entry.get('thinkingLevel')}]")
        elif entry_type == "custom":
            result = theme.fg("dim", f"[custom: {entry.get('customType')}]")
        elif entry_type == "label":
            result = theme.fg("dim", f"[label: {entry.get('label') or '(cleared)'}]")
        elif entry_type == "session_info":
            result = (
                "".join(
                    [
                        theme.fg("dim", "[title: "),
                        theme.fg("dim", entry["name"]),
                        theme.fg("dim", "]"),
                    ]
                )
                if entry.get("name")
                else "".join(
                    [
                        theme.fg("dim", "[title: "),
                        theme.italic(theme.fg("dim", "empty")),
                        theme.fg("dim", "]"),
                    ]
                )
            )
        else:
            result = ""

        return theme.bold(result) if is_selected else result

    def format_label_timestamp(self, timestamp: str) -> str:
        date = datetime.fromisoformat(timestamp).astimezone()
        now = datetime.now().astimezone()
        hours = f"{date.hour:02d}"
        minutes = f"{date.minute:02d}"
        time = f"{hours}:{minutes}"

        if date.year == now.year and date.month == now.month and date.day == now.day:
            return time

        month = date.month
        day = date.day
        if date.year == now.year:
            return f"{month}/{day} {time}"

        year = str(date.year)[-2:]
        return f"{year}/{month}/{day} {time}"

    def extract_content(self, content: Any) -> str:
        max_len = 200
        if isinstance(content, str):
            return content[:max_len]
        if isinstance(content, list):
            result = ""
            for c in content:
                if isinstance(c, dict) and c.get("type") == "text":
                    result += c.get("text", "")
                    if len(result) >= max_len:
                        return result[:max_len]
            return result
        return ""

    def has_text_content(self, content: Any) -> bool:
        if isinstance(content, str):
            return len(content.strip()) > 0
        if isinstance(content, list):
            for c in content:
                if isinstance(c, dict) and c.get("type") == "text":
                    text = c.get("text")
                    if text and len(text.strip()) > 0:
                        return True
        return False

    def format_tool_call(self, name: str, args: dict[str, Any]) -> str:
        def shorten_path(p: str) -> str:
            home = os.environ.get("HOME") or os.environ.get("USERPROFILE") or ""
            if home and p.startswith(home):
                return f"~{p[len(home) :]}"
            return p

        if name == "read":
            path = shorten_path(str(args.get("path") or args.get("file_path") or ""))
            offset = args.get("offset")
            limit = args.get("limit")
            display = path
            if offset is not None or limit is not None:
                start = offset if offset is not None else 1
                end = start + limit - 1 if limit is not None else ""
                display += f":{start}{f'-{end}' if end else ''}"
            return f"[read: {display}]"
        if name == "write":
            path = shorten_path(str(args.get("path") or args.get("file_path") or ""))
            return f"[write: {path}]"
        if name == "edit":
            path = shorten_path(str(args.get("path") or args.get("file_path") or ""))
            return f"[edit: {path}]"
        if name == "bash":
            raw_cmd = str(args.get("command") or "")
            cmd = re.sub(r"[\n\t]", " ", raw_cmd).strip()[:50]
            return f"[bash: {cmd}{'...' if len(raw_cmd) > 50 else ''}]"
        if name == "grep":
            pattern = str(args.get("pattern") or "")
            path = shorten_path(str(args.get("path") or "."))
            return f"[grep: /{pattern}/ in {path}]"
        if name == "find":
            pattern = str(args.get("pattern") or "")
            path = shorten_path(str(args.get("path") or "."))
            return f"[find: {pattern} in {path}]"
        if name == "ls":
            path = shorten_path(str(args.get("path") or "."))
            return f"[ls: {path}]"

        # Custom tool - show name and truncated JSON args
        args_str = json.dumps(args, ensure_ascii=False, separators=(",", ":"))[:40]
        whole = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
        return f"[{name}: {args_str}{'...' if len(whole) > 40 else ''}]"

    def _is_control_character(self, ch: str) -> bool:
        code = ord(ch)
        return code < 32 or code == 0x7F or (0x80 <= code <= 0x9F)

    def handle_input(self, key_data: str) -> None:
        kb = get_keybindings()
        if kb.matches(key_data, "tui.select.up"):
            self.selected_index = (
                len(self.filtered_nodes) - 1
                if self.selected_index == 0
                else self.selected_index - 1
            )
        elif kb.matches(key_data, "tui.select.down"):
            self.selected_index = (
                0
                if self.selected_index == len(self.filtered_nodes) - 1
                else self.selected_index + 1
            )
        elif kb.matches(key_data, "app.tree.foldOrUp"):
            current_id = (
                self.filtered_nodes[self.selected_index].node["entry"]["id"]
                if self.selected_index < len(self.filtered_nodes)
                else None
            )
            if (
                current_id
                and self.is_foldable(current_id)
                and current_id not in self.foldedNodes
            ):
                self.foldedNodes.add(current_id)
                self.apply_filter()
            else:
                self.selected_index = self.find_branch_segment_start("up")
        elif kb.matches(key_data, "app.tree.unfoldOrDown"):
            current_id = (
                self.filtered_nodes[self.selected_index].node["entry"]["id"]
                if self.selected_index < len(self.filtered_nodes)
                else None
            )
            if current_id and current_id in self.foldedNodes:
                self.foldedNodes.discard(current_id)
                self.apply_filter()
            else:
                self.selected_index = self.find_branch_segment_start("down")
        elif kb.matches(key_data, "tui.editor.cursorLeft") or kb.matches(
            key_data, "tui.select.pageUp"
        ):
            # Page up
            self.selected_index = max(0, self.selected_index - self.max_visible_lines)
        elif kb.matches(key_data, "tui.editor.cursorRight") or kb.matches(
            key_data, "tui.select.pageDown"
        ):
            # Page down
            self.selected_index = min(
                len(self.filtered_nodes) - 1,
                self.selected_index + self.max_visible_lines,
            )
        elif kb.matches(key_data, "tui.select.confirm"):
            selected = (
                self.filtered_nodes[self.selected_index]
                if self.filtered_nodes
                else None
            )
            if selected is not None:
                self._emit("select", selected.node["entry"]["id"])
        elif kb.matches(key_data, "tui.select.cancel"):
            if self.searchQuery:
                self.searchQuery = ""
                self.foldedNodes.clear()
                self.apply_filter()
            else:
                self._emit("cancel")
        elif kb.matches(key_data, "app.tree.filter.default"):
            # Direct filter: default
            self.filterMode = "default"
            self.foldedNodes.clear()
            self.apply_filter()
        elif kb.matches(key_data, "app.tree.filter.noTools"):
            # Toggle filter: no-tools ↔ default
            self.filterMode = "default" if self.filterMode == "no-tools" else "no-tools"
            self.foldedNodes.clear()
            self.apply_filter()
        elif kb.matches(key_data, "app.tree.filter.userOnly"):
            # Toggle filter: user-only ↔ default
            self.filterMode = (
                "default" if self.filterMode == "user-only" else "user-only"
            )
            self.foldedNodes.clear()
            self.apply_filter()
        elif kb.matches(key_data, "app.tree.filter.labeledOnly"):
            # Toggle filter: labeled-only ↔ default
            self.filterMode = (
                "default" if self.filterMode == "labeled-only" else "labeled-only"
            )
            self.foldedNodes.clear()
            self.apply_filter()
        elif kb.matches(key_data, "app.tree.filter.all"):
            # Toggle filter: all ↔ default
            self.filterMode = "default" if self.filterMode == "all" else "all"
            self.foldedNodes.clear()
            self.apply_filter()
        elif kb.matches(key_data, "app.tree.filter.cycleBackward"):
            # Cycle filter backwards
            modes: list[FilterMode] = [
                "default",
                "no-tools",
                "user-only",
                "labeled-only",
                "all",
            ]
            current_index = modes.index(self.filterMode)
            self.filterMode = modes[(current_index - 1 + len(modes)) % len(modes)]
            self.foldedNodes.clear()
            self.apply_filter()
        elif kb.matches(key_data, "app.tree.filter.cycleForward"):
            # Cycle filter forwards: default → no-tools → user-only → labeled-only → all → default
            modes: list[FilterMode] = [
                "default",
                "no-tools",
                "user-only",
                "labeled-only",
                "all",
            ]
            current_index = modes.index(self.filterMode)
            self.filterMode = modes[(current_index + 1) % len(modes)]
            self.foldedNodes.clear()
            self.apply_filter()
        elif kb.matches(key_data, "tui.editor.deleteCharBackward"):
            if len(self.searchQuery) > 0:
                self.searchQuery = self.searchQuery[:-1]
                self.foldedNodes.clear()
                self.apply_filter()
        elif kb.matches(key_data, "app.tree.editLabel"):
            selected = (
                self.filtered_nodes[self.selected_index]
                if self.filtered_nodes
                else None
            )
            if selected is not None:
                self._emit(
                    "label_edit",
                    selected.node["entry"]["id"],
                    selected.node.get("label"),
                )
        elif kb.matches(key_data, "app.tree.toggleLabelTimestamp"):
            self.showLabelTimestamps = not self.showLabelTimestamps
        else:
            has_control_chars = any(self._is_control_character(ch) for ch in key_data)
            if not has_control_chars and len(key_data) > 0:
                self.searchQuery += key_data
                self.foldedNodes.clear()
                self.apply_filter()

    def is_foldable(self, entry_id: str) -> bool:
        """Whether a node can be folded.

        A node is foldable if it has visible children and is either a root (no
        visible parent) or a segment start (visible parent has multiple visible children).
        """
        children = self.visibleChildrenMap.get(entry_id)
        if not children:
            return False
        parent_id = self.visibleParentMap.get(entry_id)
        if parent_id is None:
            return True
        siblings = self.visibleChildrenMap.get(parent_id)
        return siblings is not None and len(siblings) > 1

    def find_branch_segment_start(self, direction: Literal["up", "down"]) -> int:
        """Find the index of the next branch segment start in the given direction.

        A segment start is the first child of a branch point.
        """
        selected_id = (
            self.filtered_nodes[self.selected_index].node["entry"]["id"]
            if self.selected_index < len(self.filtered_nodes)
            else None
        )
        if not selected_id:
            return self.selected_index

        index_by_entry_id = {
            node.node["entry"]["id"]: i for i, node in enumerate(self.filtered_nodes)
        }
        current_id = selected_id
        if direction == "down":
            while True:
                children = self.visibleChildrenMap.get(current_id) or []
                if len(children) == 0:
                    return index_by_entry_id[current_id]
                if len(children) > 1:
                    return index_by_entry_id[children[0]]
                current_id = children[0]

        # direction === "up"
        while True:
            parent_id = self.visibleParentMap.get(current_id)
            if parent_id is None:
                return index_by_entry_id[current_id]
            children = self.visibleChildrenMap.get(parent_id) or []
            if len(children) > 1:
                segment_start = index_by_entry_id[current_id]
                if segment_start < self.selected_index:
                    return segment_start
            current_id = parent_id


class SearchLine(Component):
    """Component that displays the current search query."""

    def __init__(self, tree_list: TreeList) -> None:
        self.tree_list = tree_list

    def invalidate(self) -> None:
        pass

    def render(self, width: int) -> list[str]:
        query = self.tree_list.get_search_query()
        if query:
            return [
                truncate_to_width(
                    f"  {theme.fg('muted', 'Type to search:')} {theme.fg('accent', query)}",
                    width,
                )
            ]
        return [truncate_to_width(f"  {theme.fg('muted', 'Type to search:')}", width)]

    def handle_input(self, _key_data: str) -> None:
        pass


class TreeHelp(Component):
    """Component that renders tree help as semantic rows with chunk-aware wrapping."""

    def invalidate(self) -> None:
        pass

    def render(self, width: int) -> list[str]:
        items: list[str] = []
        for item_def in TREE_HELP_ITEMS:
            keys: list[Keybinding] = item_def["keys"]
            label: str = item_def["label"]
            label_first: bool = item_def.get("labelFirst", False)
            text = format_help_keys(keys)
            if not text:
                items.append(label)
                continue
            items.append(f"{label} {text}" if label_first else f"{text} {label}")

        available_width = max(1, width)
        indent = "  "
        separator = " · "
        lines: list[str] = []
        current_line = ""

        for item in items:
            if current_line:
                candidate = f"{current_line}{separator}{item}"
            elif visible_width(f"{indent}{item}") <= available_width:
                candidate = f"{indent}{item}"
            else:
                candidate = item
            if not current_line or visible_width(candidate) <= available_width:
                current_line = candidate
                continue

            lines.extend(wrap_text_with_ansi(current_line.rstrip(), available_width))
            current_line = (
                f"{indent}{item}"
                if visible_width(f"{indent}{item}") <= available_width
                else item
            )

        if current_line:
            lines.extend(wrap_text_with_ansi(current_line.rstrip(), available_width))

        return [theme.fg("muted", line) for line in lines]


TREE_HELP_ITEMS: list[dict[str, Any]] = [
    {"keys": ["tui.select.up", "tui.select.down"], "label": "move"},
    {"keys": ["tui.editor.cursorLeft", "tui.editor.cursorRight"], "label": "page"},
    {"keys": ["app.tree.foldOrUp", "app.tree.unfoldOrDown"], "label": "branch"},
    {"keys": ["app.tree.editLabel"], "label": "label"},
    {"keys": ["app.tree.toggleLabelTimestamp"], "label": "label time"},
    {
        "keys": [
            "app.tree.filter.default",
            "app.tree.filter.noTools",
            "app.tree.filter.userOnly",
            "app.tree.filter.labeledOnly",
            "app.tree.filter.all",
        ],
        "label": "filters",
        "labelFirst": True,
    },
    {
        "keys": ["app.tree.filter.cycleForward", "app.tree.filter.cycleBackward"],
        "label": "cycle",
        "labelFirst": True,
    },
]


def format_help_keys(keybindings: list[Keybinding]) -> str:
    keys: list[str] = []
    for keybinding in keybindings:
        bound = get_keybindings().get_keys(keybinding)
        if len(bound) > 0:
            keys.append(bound[0])
    if len(keys) == 0:
        return ""

    formatted = format_key_text(compact_raw_keys(keys))
    formatted = re.sub(r"\bpageUp\b", "pgup", formatted)
    formatted = re.sub(r"\bpageDown\b", "pgdn", formatted)
    formatted = re.sub(r"\bup\b", "↑", formatted)
    formatted = re.sub(r"\bdown\b", "↓", formatted)
    formatted = re.sub(r"\bleft\b", "←", formatted)
    return re.sub(r"\bright\b", "→", formatted)


def compact_raw_keys(keys: list[str]) -> str:
    if len(keys) == 1:
        return keys[0]

    parts: list[tuple[str, str]] = []
    for key in keys:
        separator_index = key.rfind("+")
        if separator_index == -1:
            parts.append(("", key))
        else:
            parts.append((key[: separator_index + 1], key[separator_index + 1 :]))

    prefix = parts[0][0]
    if prefix and all(part[0] == prefix for part in parts):
        return f"{prefix}{'/'.join(part[1] for part in parts)}"
    return "/".join(keys)


class LabelInput(Component, Focusable):
    """Label input component shown when editing a label."""

    def __init__(self, entry_id: str, current_label: str | None) -> None:
        self.entry_id = entry_id
        self.input = Input()
        self._focused = False
        self._callbacks: dict[str, Callable[..., Any] | None] = {}
        if current_label:
            self.input.set_value(current_label)

    def set_on_submit(self, callback: Callable[[str, str | None], None] | None) -> None:
        self._callbacks["submit"] = callback

    def set_on_cancel(self, callback: Callable[[], None] | None) -> None:
        self._callbacks["cancel"] = callback

    @property
    def focused(self) -> bool:
        return self._focused

    @focused.setter
    def focused(self, value: bool) -> None:
        self._focused = value
        self.input.set_focused(value)

    def invalidate(self) -> None:
        pass

    def render(self, width: int) -> list[str]:
        lines: list[str] = []
        indent = "  "
        available_width = width - len(indent)
        lines.append(
            truncate_to_width(
                f"{indent}{theme.fg('muted', 'Label (empty to remove):')}", width
            )
        )
        lines.extend(
            truncate_to_width(f"{indent}{line}", width)
            for line in self.input.render(available_width)
        )
        lines.append(
            truncate_to_width(
                f"{indent}{key_hint('tui.select.confirm', 'save')}  {key_hint('tui.select.cancel', 'cancel')}",
                width,
            )
        )
        return lines

    def handle_input(self, key_data: str) -> None:
        kb = get_keybindings()
        if kb.matches(key_data, "tui.select.confirm"):
            value = self.input.get_value().strip()
            callback = self._callbacks.get("submit")
            if callback is not None:
                callback(self.entry_id, value or None)
        elif kb.matches(key_data, "tui.select.cancel"):
            callback = self._callbacks.get("cancel")
            if callback is not None:
                callback()
        else:
            self.input.handle_input(key_data)


class TreeSelectorComponent(Container, Focusable):
    """Component that renders a session tree selector for navigation."""

    def __init__(
        self,
        tree: list[SessionTreeNode],
        current_leaf_id: str | None,
        terminal_height: int,
        on_select: Callable[[str], Any],
        on_cancel: Callable[[], None],
        on_label_change: Callable[[str, str | None], None] | None = None,
        initial_selected_id: str | None = None,
        initial_filter_mode: FilterMode | None = None,
    ) -> None:
        super().__init__()

        self._focused = False
        self.onLabelChangeCallback = on_label_change
        max_visible_lines = max(5, terminal_height // 2)

        self.tree_list = TreeList(
            tree,
            current_leaf_id,
            max_visible_lines,
            initial_selected_id,
            initial_filter_mode,
        )
        self.tree_list.set_on_select(on_select)
        self.tree_list.set_on_cancel(on_cancel)
        self.tree_list.set_on_label_edit(
            lambda entry_id, current_label: self.show_label_input(
                entry_id, current_label
            )
        )

        self.treeContainer = Container()
        self.treeContainer.add_child(self.tree_list)

        self.labelInputContainer = Container()
        self.labelInput: LabelInput | None = None

        self.add_child(Spacer(1))
        self.add_child(DynamicBorder())
        self.add_child(Text(theme.bold("  Session Tree"), 1, 0))
        self.add_child(TreeHelp())
        self.add_child(SearchLine(self.tree_list))
        self.add_child(DynamicBorder())
        self.add_child(Spacer(1))
        self.add_child(self.treeContainer)
        self.add_child(self.labelInputContainer)
        self.add_child(Spacer(1))
        self.add_child(DynamicBorder())

        if len(tree) == 0:
            timer = threading.Timer(0.1, on_cancel)
            timer.daemon = True
            timer.start()

    @property
    def focused(self) -> bool:
        return self._focused

    @focused.setter
    def focused(self, value: bool) -> None:
        self._focused = value
        # Propagate to labelInput when it's active
        if self.labelInput is not None:
            self.labelInput.focused = value

    def show_label_input(self, entry_id: str, current_label: str | None) -> None:
        self.labelInput = LabelInput(entry_id, current_label)

        def on_submit(id: str, label: str | None) -> None:
            self.tree_list.update_node_label(id, label)
            if self.onLabelChangeCallback is not None:
                self.onLabelChangeCallback(id, label)
            self.hide_label_input()

        self.labelInput.set_on_submit(on_submit)
        self.labelInput.set_on_cancel(self.hide_label_input)

        # Propagate current focused state to the new labelInput
        self.labelInput.focused = self._focused

        self.treeContainer.clear()
        self.labelInputContainer.clear()
        self.labelInputContainer.add_child(self.labelInput)

    def hide_label_input(self) -> None:
        self.labelInput = None
        self.labelInputContainer.clear()
        self.treeContainer.clear()
        self.treeContainer.add_child(self.tree_list)

    def handle_input(self, key_data: str) -> None:
        if self.labelInput is not None:
            self.labelInput.handle_input(key_data)
        else:
            self.tree_list.handle_input(key_data)

    def get_tree_list(self) -> TreeList:
        return self.tree_list

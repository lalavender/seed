"""包资源配置选择器。"""

import os
from collections.abc import Callable
from typing import Any, Literal, cast

from coding_agent.keybinding_hints import raw_key_hint
from coding_agent.theme import theme
from ui.tui import (
    Component,
    Container,
    Focusable,
    Input,
    Spacer,
    get_keybindings,
    matches_key,
    truncate_to_width,
    visible_width,
)

from .....app_config import CONFIG_DIR_NAME
from .....core.package_manager import PathMetadata, ResolvedPaths, ResolvedResource
from .....core.settings import PackageSource, SettingsManager
from ..layout.dynamic_border import DynamicBorder

ResourceType = Literal["extensions", "skills", "prompts", "themes"]

RESOURCE_TYPE_LABELS: dict[ResourceType, str] = {
    "extensions": "Extensions",
    "skills": "Skills",
    "prompts": "Prompts",
    "themes": "Themes",
}


class ResourceItem:
    path: str
    enabled: bool
    metadata: PathMetadata
    resource_type: ResourceType
    display_name: str
    group_key: str
    subgroup_key: str

    def __init__(
        self,
        path: str,
        enabled: bool,
        metadata: PathMetadata,
        resource_type: ResourceType,
        display_name: str,
        group_key: str,
        subgroup_key: str,
    ) -> None:
        self.path = path
        self.enabled = enabled
        self.metadata = metadata
        self.resource_type = resource_type
        self.display_name = display_name
        self.group_key = group_key
        self.subgroup_key = subgroup_key


class ResourceSubgroup:
    type: ResourceType
    label: str
    items: list[ResourceItem]

    def __init__(
        self, type: ResourceType, label: str, items: list[ResourceItem]
    ) -> None:
        self.type = type
        self.label = label
        self.items = items


class ResourceGroup:
    key: str
    label: str
    scope: str
    origin: Literal["package", "top-level"] | str
    source: str
    subgroups: list[ResourceSubgroup]

    def __init__(
        self,
        key: str,
        label: str,
        scope: str,
        origin: Literal["package", "top-level"] | str,
        source: str,
        subgroups: list[ResourceSubgroup],
    ) -> None:
        self.key = key
        self.label = label
        self.scope = scope
        self.origin = origin
        self.source = source
        self.subgroups = subgroups


def format_base_dir(base_dir: str) -> str:
    home_dir = os.path.expanduser("~")
    if base_dir == home_dir:
        display_path = "~"
    elif base_dir.startswith(home_dir):
        # Replace home prefix with ~, normalize separators for display
        rest = base_dir[len(home_dir) :]
        display_path = f"~{rest.replace(chr(92), '/')}"
    else:
        display_path = base_dir.replace(chr(92), "/")

    return display_path if display_path.endswith("/") else f"{display_path}/"


def get_group_label(metadata: PathMetadata, agent_dir: str) -> str:
    if metadata.get("origin") == "package":
        return f"{metadata.get('source')} ({metadata.get('scope')})"
    # Top-level resources
    if metadata.get("source") == "auto":
        base_dir = metadata.get("baseDir")
        if base_dir:
            return (
                f"User ({format_base_dir(base_dir)})"
                if metadata.get("scope") == "user"
                else f"Project ({format_base_dir(base_dir)})"
            )
        return (
            f"User ({format_base_dir(agent_dir)})"
            if metadata.get("scope") == "user"
            else f"Project ({CONFIG_DIR_NAME}/)"
        )
    return "User settings" if metadata.get("scope") == "user" else "Project settings"


def build_groups(resolved: ResolvedPaths, agent_dir: str) -> list[ResourceGroup]:
    group_map: dict[str, ResourceGroup] = {}

    def add_to_group(
        resources: list[ResolvedResource], resource_type: ResourceType
    ) -> None:
        for res in resources:
            path = res["path"]
            enabled = res["enabled"]
            metadata = res["metadata"]
            group_key = f"{metadata.get('origin')}:{metadata.get('scope')}:{metadata.get('source')}:{metadata.get('baseDir') or ''}"

            if group_key not in group_map:
                group_map[group_key] = ResourceGroup(
                    group_key,
                    get_group_label(metadata, agent_dir),
                    metadata.get("scope", ""),
                    metadata.get("origin", ""),
                    metadata.get("source", ""),
                    [],
                )

            group = group_map[group_key]
            subgroup_key = f"{group_key}:{resource_type}"

            subgroup = next(
                (sg for sg in group.subgroups if sg.type == resource_type), None
            )
            if subgroup is None:
                subgroup = ResourceSubgroup(
                    type=resource_type,
                    label=RESOURCE_TYPE_LABELS[resource_type],
                    items=[],
                )
                group.subgroups.append(subgroup)

            file_name = os.path.basename(path)
            parent_folder = os.path.basename(os.path.dirname(path))
            if resource_type == "extensions" and parent_folder != "extensions":
                display_name = f"{parent_folder}/{file_name}"
            elif resource_type == "skills" and file_name == "SKILL.md":
                display_name = parent_folder
            else:
                display_name = file_name
            subgroup.items.append(
                ResourceItem(
                    path=path,
                    enabled=enabled,
                    metadata=metadata,
                    resource_type=resource_type,
                    display_name=display_name,
                    group_key=group_key,
                    subgroup_key=subgroup_key,
                )
            )

    add_to_group(resolved["extensions"], "extensions")
    add_to_group(resolved["skills"], "skills")
    add_to_group(resolved["prompts"], "prompts")
    add_to_group(resolved["themes"], "themes")

    # Sort groups: packages first, then top-level; user before project
    groups = list(group_map.values())
    groups.sort(
        key=lambda group: (
            # a.origin === "package" sorts first
            0 if group.origin == "package" else 1,
            0 if group.scope == "user" else 1,
            group.source,
        )
    )

    # Sort subgroups within each group by type order, and items by name
    type_order: dict[ResourceType, int] = {
        "extensions": 0,
        "skills": 1,
        "prompts": 2,
        "themes": 3,
    }
    for group in groups:
        group.subgroups.sort(key=lambda sg: type_order[sg.type])
        for subgroup in group.subgroups:
            subgroup.items.sort(key=lambda item: item.display_name)

    return groups


class FlatGroup:
    type: Literal["group"]
    group: ResourceGroup

    def __init__(self, group: ResourceGroup) -> None:
        self.type = "group"
        self.group = group


class FlatSubgroup:
    type: Literal["subgroup"]
    subgroup: ResourceSubgroup
    group: ResourceGroup

    def __init__(self, subgroup: ResourceSubgroup, group: ResourceGroup) -> None:
        self.type = "subgroup"
        self.subgroup = subgroup
        self.group = group


class FlatItem:
    type: Literal["item"]
    item: ResourceItem

    def __init__(self, item: ResourceItem) -> None:
        self.type = "item"
        self.item = item


FlatEntry = FlatGroup | FlatSubgroup | FlatItem


class ConfigSelectorHeader(Component):
    def invalidate(self) -> None:
        pass

    def render(self, width: int) -> list[str]:
        title = theme.bold("Resource Configuration")
        sep = theme.fg("muted", " · ")
        hint = raw_key_hint("space", "toggle") + sep + raw_key_hint("esc", "close")
        hint_width = visible_width(hint)
        title_width = visible_width(title)
        spacing = max(1, width - title_width - hint_width)

        return [
            truncate_to_width(f"{title}{' ' * spacing}{hint}", width, ""),
            theme.fg("muted", "Type to filter resources"),
        ]


class ResourceList(Component, Focusable):
    def __init__(
        self,
        groups: list[ResourceGroup],
        settings_manager: SettingsManager,
        cwd: str,
        agent_dir: str,
        terminal_height: int | None = None,
    ) -> None:
        self.focused = False
        self.groups = groups
        self.settings_manager = settings_manager
        self.cwd = cwd
        self.agent_dir = agent_dir
        self.flatItems: list[FlatEntry] = []
        self.filtered_items: list[FlatEntry] = []
        self.selected_index = 0
        self.search_input = Input()
        # 8 lines of chrome: top spacer + top border + spacer + header (2 lines) + spacer + bottom spacer + bottom border
        chrome = 8
        self.max_visible = max(
            5, (terminal_height if terminal_height is not None else 24) - chrome
        )
        self._callbacks: dict[str, Callable[..., Any] | None] = {}
        self.build_flat_list()
        self.filtered_items = list(self.flatItems)

    def _emit(self, name: str, *args: Any) -> Any:
        callback = self._callbacks.get(name)
        return callback(*args) if callback is not None else None

    def set_on_cancel(self, callback: Callable[[], None] | None) -> None:
        self._callbacks["cancel"] = callback

    def set_on_exit(self, callback: Callable[[], None] | None) -> None:
        self._callbacks["exit"] = callback

    def set_on_toggle(
        self, callback: Callable[[ResourceItem, bool], None] | None
    ) -> None:
        self._callbacks["toggle"] = callback

    def build_flat_list(self) -> None:
        self.flatItems = []
        for group in self.groups:
            self.flatItems.append(FlatGroup(group))
            for subgroup in group.subgroups:
                self.flatItems.append(FlatSubgroup(subgroup, group))
                for item in subgroup.items:
                    self.flatItems.append(FlatItem(item))
        # Start selection on first item (not header)
        self.selected_index = next(
            (i for i, e in enumerate(self.flatItems) if e.type == "item"), -1
        )
        self.selected_index = max(self.selected_index, 0)

    def find_next_item(self, from_index: int, direction: int) -> int:
        idx = from_index + direction
        while 0 <= idx < len(self.filtered_items):
            if self.filtered_items[idx].type == "item":
                return idx
            idx += direction
        return from_index  # Stay at current if no item found

    def filter_items(self, query: str) -> None:
        if not query.strip():
            self.filtered_items = list(self.flatItems)
            self.select_first_item()
            return

        lower_query = query.lower()
        matching_items: set[int] = set()
        matching_subgroups: set[int] = set()
        matching_groups: set[int] = set()

        for entry in self.flatItems:
            if entry.type == "item":
                item = entry.item
                if (
                    lower_query in item.display_name.lower()
                    or lower_query in item.resource_type.lower()
                    or lower_query in item.path.lower()
                ):
                    matching_items.add(id(item))

        # Find which subgroups and groups contain matching items
        for group in self.groups:
            for subgroup in group.subgroups:
                for item in subgroup.items:
                    if id(item) in matching_items:
                        matching_subgroups.add(id(subgroup))
                        matching_groups.add(id(group))

        self.filtered_items = []
        for entry in self.flatItems:
            if (
                entry.type == "group"
                and id(entry.group) in matching_groups
                or entry.type == "subgroup"
                and id(entry.subgroup) in matching_subgroups
                or entry.type == "item"
                and id(entry.item) in matching_items
            ):
                self.filtered_items.append(entry)

        self.select_first_item()

    def select_first_item(self) -> None:
        first_item_index = next(
            (i for i, e in enumerate(self.filtered_items) if e.type == "item"), -1
        )
        self.selected_index = max(first_item_index, 0)

    def update_item(self, item: ResourceItem, enabled: bool) -> None:
        item.enabled = enabled
        # Update in groups too
        for group in self.groups:
            for subgroup in group.subgroups:
                found = next(
                    (
                        i
                        for i in subgroup.items
                        if i.path == item.path and i.resource_type == item.resource_type
                    ),
                    None,
                )
                if found is not None:
                    found.enabled = enabled
                    return

    def invalidate(self) -> None:
        pass

    def render(self, width: int) -> list[str]:
        lines: list[str] = []

        # Search input
        lines.extend(self.search_input.render(width))
        lines.append("")

        if len(self.filtered_items) == 0:
            lines.append(theme.fg("muted", "  No resources found"))
            return lines

        # Calculate visible range
        start_index = max(
            0,
            min(
                self.selected_index - self.max_visible // 2,
                len(self.filtered_items) - self.max_visible,
            ),
        )
        end_index = min(start_index + self.max_visible, len(self.filtered_items))

        for i in range(start_index, end_index):
            entry = self.filtered_items[i]
            is_selected = i == self.selected_index

            if entry.type == "group":
                # Main group header (no cursor)
                group_line = theme.fg("accent", theme.bold(entry.group.label))
                lines.append(truncate_to_width(f"  {group_line}", width, ""))
            elif entry.type == "subgroup":
                # Subgroup header (indented, no cursor)
                subgroup_line = theme.fg("muted", entry.subgroup.label)
                lines.append(truncate_to_width(f"    {subgroup_line}", width, ""))
            else:
                # Resource item (cursor only on items)
                item = entry.item
                cursor = "> " if is_selected else "  "
                checkbox = (
                    theme.fg("success", "[x]")
                    if item.enabled
                    else theme.fg("dim", "[ ]")
                )
                name = (
                    theme.bold(item.display_name) if is_selected else item.display_name
                )
                lines.append(
                    truncate_to_width(f"{cursor}    {checkbox} {name}", width, "...")
                )

        # Scroll indicator
        if start_index > 0 or end_index < len(self.filtered_items):
            item_count = sum(1 for e in self.filtered_items if e.type == "item")
            current_item_index = (
                sum(
                    1
                    for e in self.filtered_items[: self.selected_index]
                    if e.type == "item"
                )
                + 1
            )
            lines.append(theme.fg("dim", f"  ({current_item_index}/{item_count})"))

        return lines

    def handle_input(self, data: str) -> None:
        kb = get_keybindings()

        if kb.matches(data, "tui.select.up"):
            self.selected_index = self.find_next_item(self.selected_index, -1)
            return
        if kb.matches(data, "tui.select.down"):
            self.selected_index = self.find_next_item(self.selected_index, 1)
            return
        if kb.matches(data, "tui.select.pageUp"):
            # Jump up by maxVisible, then find nearest item
            target = max(0, self.selected_index - self.max_visible)
            while (
                target < len(self.filtered_items)
                and self.filtered_items[target].type != "item"
            ):
                target += 1
            if target < len(self.filtered_items):
                self.selected_index = target
            return
        if kb.matches(data, "tui.select.pageDown"):
            # Jump down by maxVisible, then find nearest item
            target = min(
                len(self.filtered_items) - 1, self.selected_index + self.max_visible
            )
            while target >= 0 and self.filtered_items[target].type != "item":
                target -= 1
            if target >= 0:
                self.selected_index = target
            return
        if kb.matches(data, "tui.select.cancel"):
            self._emit("cancel")
            return
        if matches_key(data, "ctrl+c"):
            self._emit("exit")
            return
        if data == " " or kb.matches(data, "tui.select.confirm"):
            entry = (
                self.filtered_items[self.selected_index]
                if self.selected_index < len(self.filtered_items)
                else None
            )
            if entry is not None and entry.type == "item":
                new_enabled = not entry.item.enabled
                self.toggle_resource(entry.item, new_enabled)
                self.update_item(entry.item, new_enabled)
                self._emit("toggle", entry.item, new_enabled)
            return

        # Pass to search input
        self.search_input.handle_input(data)
        self.filter_items(self.search_input.get_value())

    def toggle_resource(self, item: ResourceItem, enabled: bool) -> None:
        if item.metadata.get("origin") == "top-level":
            self.toggle_top_level_resource(item, enabled)
        else:
            self.toggle_package_resource(item, enabled)

    def toggle_top_level_resource(self, item: ResourceItem, enabled: bool) -> None:
        scope = item.metadata.get("scope")
        settings = (
            self.settings_manager.get_project_settings()
            if scope == "project"
            else self.settings_manager.get_global_settings()
        )

        array_key = item.resource_type
        current = list(settings.get(array_key) or [])

        # Generate pattern for this resource
        pattern = self.get_resource_pattern(item)
        disable_pattern = f"-{pattern}"
        enable_pattern = f"+{pattern}"

        # Filter out existing patterns for this resource
        def strips(p: str) -> str:
            return p[1:] if p.startswith(("!", "+", "-")) else p

        updated = [p for p in current if strips(p) != pattern]

        if enabled:
            updated.append(enable_pattern)
        else:
            updated.append(disable_pattern)

        if scope == "project":
            if array_key == "extensions":
                self.settings_manager.set_project_extension_paths(updated)
            elif array_key == "skills":
                self.settings_manager.set_project_skill_paths(updated)
            elif array_key == "prompts":
                self.settings_manager.set_project_prompt_template_paths(updated)
            elif array_key == "themes":
                self.settings_manager.set_project_theme_paths(updated)
        else:
            if array_key == "extensions":
                self.settings_manager.set_extension_paths(updated)
            elif array_key == "skills":
                self.settings_manager.set_skill_paths(updated)
            elif array_key == "prompts":
                self.settings_manager.set_prompt_template_paths(updated)
            elif array_key == "themes":
                self.settings_manager.set_theme_paths(updated)

    def toggle_package_resource(self, item: ResourceItem, enabled: bool) -> None:
        scope = item.metadata.get("scope")
        settings = (
            self.settings_manager.get_project_settings()
            if scope == "project"
            else self.settings_manager.get_global_settings()
        )

        packages: list[PackageSource] = list(settings.get("packages") or [])
        pkg_index = next(
            (
                i
                for i, pkg in enumerate(packages)
                if (pkg if isinstance(pkg, str) else pkg.get("source"))
                == item.metadata.get("source")
            ),
            -1,
        )

        if pkg_index == -1:
            return

        pkg = packages[pkg_index]

        # Convert string to object form if needed
        if isinstance(pkg, str):
            pkg = {"source": pkg}
            packages[pkg_index] = pkg
        package = cast("dict[str, Any]", pkg)

        # Get the resource array for this type
        array_key = item.resource_type
        current = list(package.get(array_key) or [])

        # Generate pattern relative to package root
        pattern = self.get_package_resource_pattern(item)
        disable_pattern = f"-{pattern}"
        enable_pattern = f"+{pattern}"

        # Filter out existing patterns for this resource
        def strips(p: str) -> str:
            return p[1:] if p.startswith(("!", "+", "-")) else p

        updated = [p for p in current if strips(p) != pattern]

        if enabled:
            updated.append(enable_pattern)
        else:
            updated.append(disable_pattern)

        package[array_key] = updated if len(updated) > 0 else None

        # Clean up empty filter object
        has_filters = any(
            package.get(key) is not None
            for key in ("extensions", "skills", "prompts", "themes")
        )
        if not has_filters:
            packages[pkg_index] = package["source"]

        if scope == "project":
            self.settings_manager.set_project_packages(packages)
        else:
            self.settings_manager.set_packages(packages)

    def get_top_level_base_dir(self, scope: str) -> str:
        return (
            os.path.join(self.cwd, CONFIG_DIR_NAME)
            if scope == "project"
            else self.agent_dir
        )

    def get_resource_pattern(self, item: ResourceItem) -> str:
        scope = item.metadata.get("scope", "user")
        base_dir = item.metadata.get("baseDir") or self.get_top_level_base_dir(scope)
        return os.path.relpath(item.path, base_dir)

    def get_package_resource_pattern(self, item: ResourceItem) -> str:
        base_dir = item.metadata.get("baseDir") or os.path.dirname(item.path)
        return os.path.relpath(item.path, base_dir)


class ConfigSelectorComponent(Container, Focusable):
    def __init__(
        self,
        resolved_paths: ResolvedPaths,
        settings_manager: SettingsManager,
        cwd: str,
        agent_dir: str,
        on_close: Callable[[], None],
        on_exit: Callable[[], None],
        request_render: Callable[[], None],
        terminal_height: int | None = None,
    ) -> None:
        super().__init__()

        self.focused = False

        groups = build_groups(resolved_paths, agent_dir)

        # Add header
        self.add_child(Spacer(1))
        self.add_child(DynamicBorder())
        self.add_child(Spacer(1))
        self.add_child(ConfigSelectorHeader())
        self.add_child(Spacer(1))

        # Resource list
        self.resourceList = ResourceList(
            groups, settings_manager, cwd, agent_dir, terminal_height
        )
        self.resourceList.set_on_cancel(on_close)
        self.resourceList.set_on_exit(on_exit)
        self.resourceList.set_on_toggle(lambda _item, _enabled: request_render())
        self.add_child(self.resourceList)

        # Bottom border
        self.add_child(Spacer(1))
        self.add_child(DynamicBorder())

    def get_resource_list(self) -> ResourceList:
        return self.resourceList

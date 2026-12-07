"""项目信任选择器。"""

from collections.abc import Callable
from typing import TypedDict, cast

from coding_agent.keybinding_hints import key_hint, raw_key_hint
from coding_agent.theme import theme
from ui.tui import Container, Spacer, Text, get_keybindings

from .....core.settings import (
    ProjectTrustOption,
    ProjectTrustStoreEntry,
    get_project_trust_options,
)
from ..layout.dynamic_border import DynamicBorder


class TrustSelection(TypedDict):
    """选择结果与需要写入的信任更新。"""

    trusted: bool
    updates: list[object]


class TrustSelectorOptions(TypedDict, total=False):
    """构造信任选择器所需的上下文。"""

    cwd: str
    savedDecision: ProjectTrustStoreEntry | None
    projectTrusted: bool
    onSelect: Callable[[TrustSelection], None]
    onCancel: Callable[[], None]


def format_decision(
    trust_path: str | None, decision: ProjectTrustStoreEntry | None
) -> str:
    """格式化已保存的信任决定及其来源路径。"""
    if decision is None:
        return "none"
    label = "trusted" if decision.get("decision") else "untrusted"
    if trust_path is not None and decision.get("path") != trust_path:
        return f"{label} (inherited from {decision.get('path')})"
    return f"{label} ({decision.get('path')})"


class TrustSelectorComponent(Container):
    """渲染项目信任选项列表。"""

    def __init__(self, options: TrustSelectorOptions) -> None:
        super().__init__()

        self.savedDecision = options.get("savedDecision")
        self.trustOptions = get_project_trust_options(options.get("cwd") or "")
        saved_index = next(
            (
                i
                for i, option in enumerate(self.trustOptions)
                if self.is_saved_option(option)
            ),
            -1,
        )
        self.selected_index = max(0, saved_index)
        self.onSelectCallback = options["onSelect"]
        self.onCancelCallback = options["onCancel"]

        self.add_child(DynamicBorder())
        self.add_child(Spacer(1))
        self.add_child(Text(theme.fg("accent", theme.bold("Project trust")), 1, 0))
        self.add_child(Text(theme.fg("muted", options["cwd"]), 1, 0))
        self.add_child(Spacer(1))
        saved_path = (
            self.trustOptions[0].get("savedPath") if self.trustOptions else None
        )
        self.add_child(
            Text(
                theme.fg(
                    "muted",
                    f"Saved decision: {format_decision(saved_path, options.get('savedDecision'))}",
                ),
                1,
                0,
            )
        )
        self.add_child(
            Text(
                theme.fg(
                    "muted",
                    f"Current session: {'trusted' if options.get('projectTrusted') else 'untrusted'}",
                ),
                1,
                0,
            )
        )
        self.add_child(Spacer(1))

        self.listContainer = Container()
        self.add_child(self.listContainer)
        self.add_child(Spacer(1))
        self.add_child(
            Text(
                raw_key_hint("↑↓", "navigate")
                + "  "
                + key_hint("tui.select.confirm", "save")
                + "  "
                + key_hint("tui.select.cancel", "cancel"),
                1,
                0,
            )
        )
        self.add_child(Spacer(1))
        self.add_child(DynamicBorder())

        self.update_list()

    def is_saved_option(self, option: ProjectTrustOption) -> bool:
        """判断选项是否与已保存的信任决定匹配。"""
        return (
            option.get("savedPath") is not None
            and self.savedDecision is not None
            and self.savedDecision.get("decision") == option.get("trusted")
            and self.savedDecision.get("path") == option.get("savedPath")
        )

    def update_list(self) -> None:
        """按当前选中项和保存状态重绘列表。"""
        self.listContainer.clear()
        for i, option in enumerate(self.trustOptions):
            if option is None:
                continue

            is_selected = i == self.selected_index
            is_current = self.is_saved_option(option)
            checkmark = theme.fg("success", " ✓") if is_current else ""
            prefix = theme.fg("accent", "→ ") if is_selected else "  "
            label = (
                theme.fg("accent", option["label"])
                if is_selected
                else theme.fg("text", option["label"])
            )
            self.listContainer.add_child(Text(f"{prefix}{label}{checkmark}", 1, 0))

    def handle_input(self, key_data: str) -> None:
        """处理导航、确认和取消按键。"""
        kb = get_keybindings()
        if kb.matches(key_data, "tui.select.up") or key_data == "k":
            self.selected_index = max(0, self.selected_index - 1)
            self.update_list()
        elif kb.matches(key_data, "tui.select.down") or key_data == "j":
            self.selected_index = min(
                len(self.trustOptions) - 1, self.selected_index + 1
            )
            self.update_list()
        elif kb.matches(key_data, "tui.select.confirm") or key_data == "\n":
            selected = (
                self.trustOptions[self.selected_index] if self.trustOptions else None
            )
            if selected is not None:
                self.onSelectCallback(
                    {
                        "trusted": selected["trusted"],
                        "updates": cast("list[object]", selected.get("updates") or []),
                    }
                )
        elif kb.matches(key_data, "tui.select.cancel"):
            self.onCancelCallback()

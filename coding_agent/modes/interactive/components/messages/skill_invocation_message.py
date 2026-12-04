"""skill 调用消息组件。"""

from typing import TYPE_CHECKING

from coding_agent.modes.interactive.theme.theme import get_markdown_theme, theme
from ui.tui import Box, DefaultTextStyle, Markdown, MarkdownTheme, Text

from .....utils.text import BOLD_OFF, BOLD_ON
from ..tool_ui.keybinding_hints import expand_hint

if TYPE_CHECKING:
    from coding_agent.core.agent_session import ParsedSkillBlock


class SkillInvocationMessageComponent(Box):
    """Component that renders a skill invocation message with collapsed/expanded state.

    Uses same background color as custom messages for visual consistency.
    Only renders the skill block itself - user message is rendered separately.
    """

    def __init__(
        self, skill_block: ParsedSkillBlock, markdown_theme: MarkdownTheme | None = None
    ) -> None:
        super().__init__(1, 1, lambda t: theme.bg("customMessageBg", t))
        self.expanded = False
        self.skill_block = skill_block
        self.markdown_theme = (
            markdown_theme if markdown_theme is not None else get_markdown_theme()
        )
        self.update_display()

    def setExpanded(self, expanded: bool) -> None:  # noqa: N802 - 组件公共方法待迁移
        """切换折叠/展开状态并重绘。"""
        self.expanded = expanded
        self.update_display()

    def handle_click(self, _x: int, _y: int, _width: int) -> bool:
        """Toggle expanded state when the block is double-clicked."""
        self.setExpanded(not self.expanded)
        return True

    def invalidate(self) -> None:
        super().invalidate()
        self.update_display()

    def update_display(self) -> None:
        """按当前展开状态重建内容。"""
        self.clear()

        if self.expanded:
            # Expanded: label + skill name header + full content
            label = theme.fg("customMessageLabel", BOLD_ON + "[skill]" + BOLD_OFF)
            self.add_child(Text(label, 0, 0))
            header = f"**{self.skill_block.get('name')}**\n\n"
            self.add_child(
                Markdown(
                    header + (self.skill_block.get("content") or ""),
                    0,
                    0,
                    self.markdown_theme,
                    DefaultTextStyle(
                        color=lambda text: theme.fg("customMessageText", text)
                    ),
                )
            )
        else:
            # Collapsed: single line - [skill] name (hint to expand)
            line = (
                theme.fg("customMessageLabel", BOLD_ON + "[skill]" + BOLD_OFF + " ")
                + theme.fg("customMessageText", self.skill_block.get("name") or "")
                + " ("
                + expand_hint("to expand")
                + ")"
            )
            self.add_child(Text(line, 0, 0))

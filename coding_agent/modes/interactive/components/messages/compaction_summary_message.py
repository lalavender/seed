"""Compaction rendering."""

from typing import TYPE_CHECKING

from coding_agent.modes.interactive.theme.theme import get_markdown_theme, theme
from ui.tui import Box, DefaultTextStyle, Markdown, MarkdownTheme, Spacer, Text

from .....utils.text import BOLD_OFF, BOLD_ON
from ..tool_ui.keybinding_hints import expand_hint

if TYPE_CHECKING:
    from coding_agent.core.runtime import CompactionSummaryMessage


class CompactionSummaryMessageComponent(Box):
    """Component that renders a compaction message with collapsed/expanded state.

    Uses same background color as custom messages for visual consistency.
    """

    def __init__(
        self,
        message: CompactionSummaryMessage,
        markdown_theme: MarkdownTheme | None = None,
    ) -> None:
        super().__init__(1, 1, lambda t: theme.bg("customMessageBg", t))
        self.expanded = False
        self.message = message
        self.markdown_theme = (
            markdown_theme if markdown_theme is not None else get_markdown_theme()
        )
        self.update_display()

    def setExpanded(self, expanded: bool) -> None:  # noqa: N802 - 组件公共方法待迁移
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
        self.clear()

        # ``Number.prototype.toLocaleString()`` defaults to en-US grouping.
        token_str = format(self.message.get("tokensBefore") or 0, ",")
        label = theme.fg("customMessageLabel", BOLD_ON + "[compaction]" + BOLD_OFF)
        self.add_child(Text(label, 0, 0))
        self.add_child(Spacer(1))

        if self.expanded:
            header = f"**Compacted from {token_str} tokens**\n\n"
            self.add_child(
                Markdown(
                    header + self.message.get("summary"),
                    0,
                    0,
                    self.markdown_theme,
                    DefaultTextStyle(
                        color=lambda text: theme.fg("customMessageText", text)
                    ),
                )
            )
        else:
            self.add_child(
                Text(
                    theme.fg(
                        "customMessageText", f"Compacted from {token_str} tokens ("
                    )
                    + expand_hint("to expand")
                    + theme.fg("customMessageText", ")"),
                    0,
                    0,
                )
            )

"""用户消息组件。"""

from coding_agent.theme import get_markdown_theme, theme
from ui.tui import (
    Box,
    Container,
    DefaultTextStyle,
    Markdown,
    MarkdownOptions,
    MarkdownTheme,
)

from .....utils.text import OSC133_ZONE_END, OSC133_ZONE_FINAL, OSC133_ZONE_START
from ...output_layout import get_output_pad
from .transforms import apply_markdown_transforms


class UserMessageComponent(Container):
    """渲染用户消息。"""

    def __init__(self, text: str, markdown_theme: MarkdownTheme | None = None) -> None:
        super().__init__()
        if markdown_theme is None:
            markdown_theme = get_markdown_theme()
        self.contentBox = Box(
            get_output_pad(), 1, lambda content: theme.bg("userMessageBg", content)
        )
        self.contentBox.add_child(
            Markdown(
                apply_markdown_transforms(text, "user"),
                0,
                0,
                markdown_theme,
                DefaultTextStyle(
                    color=lambda content: theme.fg("userMessageText", content)
                ),
                MarkdownOptions(preserve_ordered_list_markers=True),
            )
        )
        self.add_child(self.contentBox)

    def render(self, width: int) -> list[str]:
        """渲染消息并写入 OSC 133 区域标记。"""
        lines = super().render(width)
        if len(lines) == 0:
            return lines

        lines[0] = OSC133_ZONE_START + lines[0]
        lines[-1] = OSC133_ZONE_END + OSC133_ZONE_FINAL + lines[-1]
        return lines

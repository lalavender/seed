"""assistant 消息组件。"""

from typing import TYPE_CHECKING

from coding_agent.theme import get_markdown_theme, theme
from ui.tui import (
    Component,
    Container,
    DefaultTextStyle,
    Markdown,
    MarkdownTheme,
    Spacer,
    Text,
)
from ui.tui.terminal_base import mouse_reporting_enabled

from .....utils.text import OSC133_ZONE_END, OSC133_ZONE_FINAL, OSC133_ZONE_START
from ...output_layout import get_output_pad
from .transforms import apply_markdown_transforms

if TYPE_CHECKING:
    from ai.types import AssistantMessage, TextContent, ThinkingContent, ToolCall

type MessageBlock = "TextContent | ThinkingContent | ToolCall"


def _has_visible_content(content: MessageBlock) -> bool:
    """判断内容块是否有可展示的文本或 thinking。"""
    if content["type"] == "text":
        return bool(content["text"].strip())
    if content["type"] == "thinking":
        return bool(content["thinking"].strip())
    return False


class ThinkingBlockComponent:
    """Collapsible markdown thinking block with a clickable header."""

    def __init__(
        self,
        index: int,
        text: str,
        expanded: bool,
        markdown_theme: MarkdownTheme,
        collapsed_label: str,
    ) -> None:
        self.index = index
        self.text = text
        self.expanded = expanded
        self.markdown_theme = markdown_theme
        self.collapsed_label = collapsed_label
        self.header: Component | None = None
        self.content: Component | None = None
        self.build()

    def build(self) -> None:
        """按展开状态构建标题或正文。"""
        if self.expanded:
            self.header = None
            self.content = Markdown(
                self.text,
                1,
                0,
                self.markdown_theme,
                DefaultTextStyle(
                    color=lambda text: theme.fg("thinkingText", text),
                    italic=True,
                ),
            )
            return
        hint = "double-click to expand" if mouse_reporting_enabled() else "expand"
        label = theme.italic(theme.fg("thinkingText", self.collapsed_label))
        self.header = Text(label + theme.fg("dim", f" ({hint})"), get_output_pad(), 0)
        self.content = None

    def handle_click(self, _x: int, _y: int, _width: int) -> bool:
        """Toggle expansion when anywhere in the block is double-clicked."""
        self.expanded = not self.expanded
        self.build()
        return True

    def invalidate(self) -> None:
        if self.header is not None:
            self.header.invalidate()
        if self.content is not None:
            self.content.invalidate()

    def render(self, width: int) -> list[str]:
        """依次渲染标题和正文。"""
        lines: list[str] = []
        if self.header is not None:
            lines.extend(self.header.render(width))
        if self.content is not None:
            lines.extend(self.content.render(width))
        return lines


class AssistantMessageComponent(Container):
    """渲染完整的 assistant 消息。"""

    def __init__(
        self,
        message: AssistantMessage | None = None,
        hideThinkingBlock: bool = False,  # noqa: N803 - 构造器关键字参数由调用方约定
        markdown_theme: MarkdownTheme | None = None,
        hidden_thinking_label: str = "Thinking...",
        thinking_expanded: dict[int, bool] | None = None,
    ) -> None:
        super().__init__()

        self.hide_thinking_block = hideThinkingBlock
        self.markdown_theme = (
            markdown_theme if markdown_theme is not None else get_markdown_theme()
        )
        self.hidden_thinking_label = hidden_thinking_label
        self.last_message: AssistantMessage | None = None
        self.has_tool_calls = False
        self.thinking_expanded = (
            thinking_expanded if thinking_expanded is not None else {}
        )
        # 按内容块下标复用 Markdown，流式追加时保留增量解析缓存。
        self._text_components: dict[int, Markdown] = {}

        # Container for text/thinking content
        self.contentContainer = Container()
        self.add_child(self.contentContainer)

        if message is not None:
            self.update_content(message)

    def invalidate(self) -> None:
        super().invalidate()
        if self.last_message is not None:
            self.update_content(self.last_message)

    def set_hide_thinking_block(self, hide: bool) -> None:
        """设置是否默认隐藏 thinking 块。"""
        self.hide_thinking_block = hide
        self.thinking_expanded.clear()
        if self.last_message is not None:
            self.update_content(self.last_message)

    def set_hidden_thinking_label(self, label: str) -> None:
        """设置隐藏 thinking 块时显示的标题。"""
        self.hidden_thinking_label = label
        if self.last_message is not None:
            self.update_content(self.last_message)

    def handle_click(self, x: int, y: int, width: int) -> bool:
        """Toggle the thinking block whose header row was clicked."""
        offset = 0
        for child in self.contentContainer.children:
            lines = child.render(width)
            if offset <= y < offset + len(lines):
                if not isinstance(child, ThinkingBlockComponent):
                    return False
                if not child.handle_click(x, y - offset, width):
                    return False
                self.thinking_expanded[child.index] = child.expanded
                if self.last_message is not None:
                    self.update_content(self.last_message)
                return True
            offset += len(lines)
        return False

    def render(self, width: int) -> list[str]:
        lines = super().render(width)
        if self.has_tool_calls or len(lines) == 0:
            return lines

        lines[0] = OSC133_ZONE_START + lines[0]
        lines[-1] = OSC133_ZONE_END + OSC133_ZONE_FINAL + lines[-1]
        return lines

    def update_content(self, message: AssistantMessage) -> None:
        """按消息内容重建文本、thinking 与错误提示。"""
        self.last_message = message

        # Clear content container
        self.contentContainer.clear()

        has_visible_content = any(
            _has_visible_content(c) for c in message.get("content") or []
        )

        if has_visible_content:
            self.contentContainer.add_child(Spacer(1))

        # Render content in order
        content = message.get("content") or []
        next_text_components: dict[int, Markdown] = {}
        for i in range(len(content)):
            block = content[i]
            if block["type"] == "text":
                text = block["text"].strip()
                if not text:
                    continue
                text = apply_markdown_transforms(text, "assistant")
                markdown = self._text_components.get(i)
                if markdown is not None and text.startswith(markdown.text):
                    markdown.set_text(text)
                else:
                    # assistant 文本无背景；paddingY=0 避免工具执行前的额外空行。
                    markdown = Markdown(text, get_output_pad(), 0, self.markdown_theme)
                next_text_components[i] = markdown
                self.contentContainer.add_child(markdown)
            elif block["type"] == "thinking":
                thinking = block["thinking"].strip()
                if not thinking:
                    continue
                # 仅当后面还有可见内容时补一个空行，避免工具调用前出现多余空行。
                has_visible_content_after = any(
                    _has_visible_content(c) for c in content[i + 1 :]
                )

                expanded = self.thinking_expanded.get(i, not self.hide_thinking_block)
                self.contentContainer.add_child(
                    ThinkingBlockComponent(
                        i,
                        thinking,
                        expanded,
                        self.markdown_theme,
                        self.hidden_thinking_label,
                    )
                )
                if has_visible_content_after:
                    self.contentContainer.add_child(Spacer(1))

        self._text_components = next_text_components

        # Check if aborted - show after partial content
        # But only if there are no tool calls (tool execution components will show the error)
        has_tool_calls = any(c["type"] == "toolCall" for c in content)
        self.has_tool_calls = has_tool_calls
        if not has_tool_calls:
            if message.get("stopReason") == "aborted":
                abort_message = (
                    message.get("errorMessage")
                    if message.get("errorMessage")
                    and message.get("errorMessage") != "Request was aborted"
                    else "Operation aborted"
                )
                if has_visible_content:
                    self.contentContainer.add_child(Spacer(1))
                else:
                    self.contentContainer.add_child(Spacer(1))
                self.contentContainer.add_child(
                    Text(theme.fg("error", abort_message or ""), get_output_pad(), 0)
                )
            elif message.get("stopReason") == "error":
                error_msg = message.get("errorMessage") or "Unknown error"
                self.contentContainer.add_child(Spacer(1))
                self.contentContainer.add_child(
                    Text(theme.fg("error", f"Error: {error_msg}"), get_output_pad(), 0)
                )

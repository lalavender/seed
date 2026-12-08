"""扩展自定义消息组件。"""

from typing import TYPE_CHECKING, Any

from coding_agent.core.extensions.types import MessageRenderer
from coding_agent.theme import get_markdown_theme, theme
from ui.tui import (
    Box,
    Component,
    Container,
    DefaultTextStyle,
    Markdown,
    MarkdownTheme,
    Spacer,
    Text,
)

from .....utils.text import BOLD_OFF, BOLD_ON
from ...output_layout import get_output_pad

if TYPE_CHECKING:
    from coding_agent.core.runtime import CustomMessage


class CustomMessageComponent(Container):
    """Component that renders a custom message entry from extensions.

    Uses distinct styling to differentiate from user messages.
    """

    def __init__(
        self,
        message: CustomMessage,
        custom_renderer: MessageRenderer | None = None,
        markdown_theme: MarkdownTheme | None = None,
    ) -> None:
        super().__init__()
        self.message = message
        self.custom_renderer = custom_renderer
        self.markdown_theme = (
            markdown_theme if markdown_theme is not None else get_markdown_theme()
        )
        self.customComponent: Component | None = None
        self._expanded = False

        self.add_child(Spacer(1))

        # Create box with purple background (used for default rendering)
        self.box = Box(get_output_pad(), 1, lambda t: theme.bg("customMessageBg", t))

        self.rebuild()

    def setExpanded(self, expanded: bool) -> None:  # noqa: N802 - 组件公共方法待迁移
        """切换展开状态；仅在状态变化时重建内容。"""
        if self._expanded != expanded:
            self._expanded = expanded
            self.rebuild()

    def handle_click(self, _x: int, _y: int, _width: int) -> bool:
        """Toggle expanded state when the message block is double-clicked."""
        self.setExpanded(not self._expanded)
        return True

    def invalidate(self) -> None:
        super().invalidate()
        self.rebuild()

    def rebuild(self) -> None:
        """优先使用自定义渲染器，否则按默认样式重建消息。"""
        # 移除上一次的内容组件
        if self.customComponent is not None:
            self.remove_child(self.customComponent)
            self.customComponent = None
        self.remove_child(self.box)

        # Try custom renderer first - it handles its own styling
        if self.custom_renderer is not None:
            try:
                component = self.custom_renderer(
                    self.message, {"expanded": self._expanded}, theme
                )
                if component is not None:
                    # Custom renderer provides its own styled component
                    self.customComponent = component
                    self.add_child(component)
                    return
            except Exception:  # noqa: BLE001, S110 - mirrors the source's catch
                # Fall through to default rendering
                pass

        # Default rendering uses our box
        self.add_child(self.box)
        self.box.clear()

        # Default rendering: label + content
        label = theme.fg(
            "customMessageLabel",
            f"{BOLD_ON}[{self.message.get('customType')}]{BOLD_OFF}",
        )
        self.box.add_child(Text(label, 0, 0))
        self.box.add_child(Spacer(1))

        # Extract text content
        content: Any = self.message.get("content")
        if isinstance(content, str):
            text = content
        else:
            text = "\n".join(
                c.get("text") or "" for c in content or [] if c.get("type") == "text"
            )

        self.box.add_child(
            Markdown(
                text,
                0,
                0,
                self.markdown_theme,
                DefaultTextStyle(
                    color=lambda text: theme.fg("customMessageText", text)
                ),
            )
        )

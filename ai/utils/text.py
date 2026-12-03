"""从消息内容中提取文本的辅助函数。"""

from collections.abc import Sequence
from typing import Any

from ..types import ImageContent, TextContent, ThinkingContent, ToolCall

type Content = TextContent | ImageContent | ThinkingContent | ToolCall


def content_text(content: str | Sequence[Content], separator: str = "\n") -> str:
    """从消息内容中提取并连接文本。"""
    if isinstance(content, str):
        return content
    texts = [block["text"] for block in content if block["type"] == "text"]
    return separator.join(texts)


def get_system_message_text(message: Any) -> str:
    """把 system 消息渲染为完整 prompt：其内容后跟其 sections。"""
    parts = [content_text(message["content"])]
    parts.extend(
        text for text in (message.get("sections") or {}).values() if text is not None
    )
    return "\n\n".join(part for part in parts if part)


def render_system_message_update(message: Any) -> str:
    """为接受会话中途 system 消息的 API 渲染后续 system 消息。

    用名称框定 section 变化，使模型能把它们与开头的 prompt 关联起来。此框定仅在请求时使用，可能随版本变化。
    """
    parts: list[str] = []
    text = content_text(message["content"])
    if text:
        parts.append(text)
    for name, value in (message.get("sections") or {}).items():
        parts.append(
            f'Removed system prompt section "{name}".'
            if value is None
            else f'Updated system prompt section "{name}":\n\n{value}'
        )
    return "\n\n".join(parts)

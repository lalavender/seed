"""从消息内容中提取文本的辅助函数。"""

from collections.abc import Sequence
from typing import Any

from ..types import ImageContent, TextContent, ThinkingContent, ToolCall

type Content = TextContent | ImageContent | ThinkingContent | ToolCall


def content_text(content: str | Sequence[Content], separator: str = "\n") -> str:
    """Extract and join text from message content."""
    if isinstance(content, str):
        return content
    texts = [block["text"] for block in content if block["type"] == "text"]
    return separator.join(texts)


def get_system_message_text(message: Any) -> str:
    """Render a system message as a complete prompt: its content followed by its sections."""
    parts = [content_text(message["content"])]
    parts.extend(
        text for text in (message.get("sections") or {}).values() if text is not None
    )
    return "\n\n".join(part for part in parts if part)


def render_system_message_update(message: Any) -> str:
    """Render a later system message for APIs that accept system messages mid-conversation.

    Section changes are framed by name so the model can relate them to the leading
    prompt. This framing is request-time only and may change between versions.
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


def owned_slice(text: str, start: int, end: int | None = None) -> str:
    """``text.slice(start, end)`` as a string of its own.

    Python slices already copy, so this is a plain slice.
    """
    return text[start:] if end is None else text[start:end]

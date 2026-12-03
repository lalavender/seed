"""估算上下文与消息的 token 用量。"""

import math
from collections.abc import Sequence
from typing import Any, TypedDict

from ..types import AssistantMessage, ImageContent, Message, TextContent, Usage
from .error_body import safe_json_stringify
from .text import get_system_message_text

CHARS_PER_TOKEN = 3.5
ESTIMATED_IMAGE_CHARS = 4800


class ContextUsageEstimate(TypedDict):
    # 估算的上下文 token 总数。
    tokens: int
    # 最近适用的 assistant usage 块报告的 token 数。
    usageTokens: int
    # 最近适用的 assistant usage 块之后的估算 token 数。
    trailingTokens: int
    # 提供 usage 的适用消息索引；不存在时为 None。
    lastUsageIndex: int | None


def calculate_context_tokens(usage: Usage) -> int:
    return usage.get("totalTokens") or (
        usage["input"] + usage["output"] + usage["cacheRead"] + usage["cacheWrite"]
    )


def estimate_text_and_image_content_chars(
    content: str | Sequence[TextContent | ImageContent],
) -> int:
    if isinstance(content, str):
        return len(content)
    chars = 0
    for block in content:
        chars += (
            len(block["text"]) if block["type"] == "text" else ESTIMATED_IMAGE_CHARS
        )
    return chars


def estimate_text_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def estimate_text_and_image_content_tokens(
    content: str | Sequence[TextContent | ImageContent],
) -> int:
    return math.ceil(estimate_text_and_image_content_chars(content) / CHARS_PER_TOKEN)


def estimate_message_tokens(message: Message) -> int:
    chars = 0

    if message["role"] == "system":
        return (
            estimate_text_tokens(get_system_message_text(message))
            + _estimate_tools_tokens(message.get("toolsAdded"))
            + _estimate_tools_tokens(message.get("toolsRemoved"))
        )
    if message["role"] == "user":
        return estimate_text_and_image_content_tokens(message["content"])
    if message["role"] == "toolResult":
        return estimate_text_and_image_content_tokens(message["content"])

    for block in message["content"]:
        if block["type"] == "text":
            chars += len(block["text"])
        elif block["type"] == "thinking":
            chars += len(block["thinking"])
        else:
            chars += len(block["name"]) + len(safe_json_stringify(block["arguments"]))
    return math.ceil(chars / CHARS_PER_TOKEN)


def _get_last_assistant_usage_info(
    messages: Sequence[Message],
) -> tuple[Usage, int] | None:
    latest_prefix_timestamp = float("-inf")
    usage_info: tuple[Usage, int] | None = None

    for index, message in enumerate(messages):
        if message["role"] == "assistant":
            assistant: AssistantMessage = message
            # 此后插入了更新的前缀消息（例如压缩摘要），
            # 因此其 usage 无法描述当前前缀。
            usage_applies_to_prefix = assistant["timestamp"] >= latest_prefix_timestamp
            if (
                usage_applies_to_prefix
                and assistant["stopReason"] != "aborted"
                and assistant["stopReason"] != "error"
                and calculate_context_tokens(assistant["usage"]) > 0
            ):
                usage_info = (assistant["usage"], index)
        latest_prefix_timestamp = max(latest_prefix_timestamp, message["timestamp"])

    return usage_info


def estimate_context_tokens(context: Any) -> ContextUsageEstimate:
    messages: Sequence[Message] = (
        context["messages"] if isinstance(context, dict) else context
    )
    usage_info = _get_last_assistant_usage_info(messages)
    if usage_info is not None:
        usage_tokens = calculate_context_tokens(usage_info[0])
        trailing_tokens = 0
        for message in messages[usage_info[1] + 1 :]:
            trailing_tokens += estimate_message_tokens(message)
        return {
            "tokens": usage_tokens + trailing_tokens,
            "usageTokens": usage_tokens,
            "trailingTokens": trailing_tokens,
            "lastUsageIndex": usage_info[1],
        }

    tokens = 0
    for message in messages:
        tokens += estimate_message_tokens(message)
    return {
        "tokens": tokens,
        "usageTokens": 0,
        "trailingTokens": tokens,
        "lastUsageIndex": None,
    }


def _estimate_tools_tokens(tools: Sequence[Any] | None) -> int:
    if not tools:
        return 0
    return estimate_text_tokens(safe_json_stringify(tools))

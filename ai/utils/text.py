"""文本内容、转录归一化、Unicode 清理与稳定哈希."""

import hashlib
import re
from collections.abc import Sequence
from typing import Any, Literal, TypedDict, cast

from ..types import (
    Context,
    ImageContent,
    Message,
    SystemMessage,
    TextContent,
    ThinkingContent,
    Tool,
    ToolCall,
    TranscriptContext,
)

type Content = TextContent | ImageContent | ThinkingContent | ToolCall


def content_text(content: str | Sequence[Content], separator: str = "\n") -> str:
    """从消息内容中提取并连接文本."""
    if isinstance(content, str):
        return content
    texts = [block["text"] for block in content if block["type"] == "text"]
    return separator.join(texts)


def get_system_message_text(message: Any) -> str:
    """把 system 消息渲染为完整 prompt：其内容后跟其 sections."""
    parts = [content_text(message["content"])]
    parts.extend(
        text for text in (message.get("sections") or {}).values() if text is not None
    )
    return "\n\n".join(part for part in parts if part)


def render_system_message_update(message: Any) -> str:
    """为接受会话中途 system 消息的 API 渲染后续 system 消息.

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


type TranscriptMessages = Sequence[Any]

type TranscriptToolSupport = Literal["none", "additions", "changes"]


class TranscriptTools(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    # 顶层请求字段中发送的工具。
    requestTools: list[Tool]
    # 前置 system 消息的数量，其工具变更已由 `requestTools`
    # 持有。后续每条 system 消息在原地携带自己的工具变更。
    foldedSystemMessages: int


def create_initial_system_message(
    system_prompt: str | None, tools: list[Tool] | None
) -> SystemMessage | None:
    """为 prompt 和工具集构建前置 system 消息.

    两者都为空时返回 None，使空对话记录保持为空。
    """
    has_system_prompt = system_prompt is not None and len(system_prompt) > 0
    has_tools = tools is not None and len(tools) > 0
    if not has_system_prompt and not has_tools:
        return None
    message: SystemMessage = {
        "role": "system",
        "content": system_prompt or "",
        "timestamp": 0,
    }
    if has_tools:
        message["toolsAdded"] = tools
    return message


def normalize_context(context: Context) -> TranscriptContext:
    """把 ``Context.systemPrompt`` 和 ``Context.tools`` 折叠进前置 system 消息.

    这是唯一产生 :class:`TranscriptContext` 的入口；所有面向 provider 的函数都期望这个结果。
    """
    initial_message = create_initial_system_message(
        context.get("systemPrompt"), context.get("tools")
    )
    messages = (
        [initial_message, *context["messages"]]
        if initial_message
        else context["messages"]
    )
    return {"messages": messages}


def _is_system_message(message: Any) -> bool:
    return bool(message["role"] == "system")


def get_initial_system_message(messages: TranscriptMessages) -> SystemMessage | None:
    """如果对话记录以 system 消息开头，返回该前置 system 消息."""
    first = messages[0] if messages else None
    return cast("SystemMessage", first) if first and _is_system_message(first) else None


def without_initial_system_message(messages: list[Message]) -> list[Message]:
    """为把 prompt 放在消息列表之外的 API 丢弃前置 system 消息."""
    return messages[1:] if get_initial_system_message(messages) else messages


def get_current_tools(messages: TranscriptMessages) -> list[Tool]:
    """按顺序应用每个对话记录增量后，解析可用工具."""
    tools: dict[str, Tool] = {}
    for message in messages:
        if not _is_system_message(message):
            continue
        for tool in message.get("toolsRemoved") or []:
            tools.pop(tool["name"], None)
        for tool in message.get("toolsAdded") or []:
            tools[tool["name"]] = tool
    return list(tools.values())


def get_current_system_message(messages: TranscriptMessages) -> SystemMessage | None:
    """把所有 system 消息重放为一条带当前 prompt 和工具的前置 system 消息."""
    content: list[str] = []
    sections: dict[str, str | None] = {}
    timestamp: int | None = None
    for message in messages:
        if not _is_system_message(message):
            continue
        if timestamp is None:
            timestamp = message["timestamp"]
        text = content_text(message["content"])
        if text:
            content.append(text)
        for name, value in (message.get("sections") or {}).items():
            if value is None:
                sections.pop(name, None)
            else:
                sections[name] = value
    tools = get_current_tools(messages)
    if timestamp is None and not tools:
        return None
    head: SystemMessage = {
        "role": "system",
        "content": "\n\n".join(content),
        "timestamp": timestamp or 0,
    }
    if sections:
        head["sections"] = sections
    if tools:
        head["toolsAdded"] = tools
    return head


def collapse_system_messages(context: TranscriptContext) -> TranscriptContext:
    """为没有会话中途 system 消息的 API 重建对话记录."""
    head = get_current_system_message(context["messages"])
    messages = [
        message for message in context["messages"] if message["role"] != "system"
    ]
    return cast(
        "TranscriptContext",
        {"messages": [head, *messages] if head else messages},
    )


def resolve_transcript(
    context: TranscriptContext, supports_mid_convo_system_messages: bool | None
) -> TranscriptContext:
    """模型接受时保留后续 system 消息的位置；否则折叠它们."""
    return (
        context
        if supports_mid_convo_system_messages
        else collapse_system_messages(context)
    )


def get_declared_tools(messages: TranscriptMessages) -> list[Tool]:
    """对话记录工具状态引用的每个定义，按首次声明顺序."""
    definitions: dict[str, Tool] = {}
    for message in messages:
        if not _is_system_message(message):
            continue
        for tool in message.get("toolsAdded") or []:
            definitions[tool["name"]] = tool
    return list(definitions.values())


def _find_last_non_additive_tool_change(system_messages: Sequence[Any]) -> int:
    """最后一条含移除或同名重定义的 system 消息索引，或 -1."""
    declared: set[str] = set()
    last = -1
    for index, message in enumerate(system_messages):
        if message.get("toolsRemoved"):
            last = index
        for tool in message.get("toolsAdded") or []:
            if tool["name"] in declared:
                last = index
            declared.add(tool["name"])
    return last


def resolve_transcript_tools(
    messages: TranscriptMessages, support: TranscriptToolSupport
) -> TranscriptTools:
    """把工具声明拆分到顶层请求字段和原地变更之间."""
    system_messages = [message for message in messages if _is_system_message(message)]
    if support == "none":
        return {
            "requestTools": get_current_tools(system_messages),
            "foldedSystemMessages": len(system_messages),
        }
    if support == "changes":
        return {"requestTools": [], "foldedSystemMessages": 0}
    folded = max(
        1 if get_initial_system_message(messages) else 0,
        _find_last_non_additive_tool_change(system_messages) + 1,
    )
    return {
        "requestTools": get_current_tools(system_messages[:folded]),
        "foldedSystemMessages": folded,
    }


_UNPAIRED_SURROGATE = re.compile(
    "[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]"
)


def sanitize_surrogates(text: str) -> str:
    """移除未配对的 Unicode surrogate.

    未配对的 surrogate 会让许多 provider API 的 JSON 序列化失败。正确配对的 surrogate（emoji 和其他基本多文种平面之外的字符）会保留。
    """
    return _UNPAIRED_SURROGATE.sub("", text)


def short_hash(string: str) -> str:
    """跨进程稳定的 64 位哈希，输出 16 个十六进制字符.

    BLAKE2b 在 C 中实现，适合长对话；替代原先逐 UTF-16 code unit 的
    cyrb53 移植。它只用于本地生成的 ID 和前缀比较，不参与协议字段格式。
    """
    digest = hashlib.blake2b(
        string.encode("utf-8", "surrogatepass"), digest_size=8
    ).digest()
    return digest.hex()

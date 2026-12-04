"""App 消息类型与 LLM 转换。"""

from typing import Any, cast

from ai.types import ImageContent, Message, TextContent

from ..types import (
    AgentMessage,
    BashExecutionMessage,
    BranchSummaryMessage,
    CompactionSummaryMessage,
    CustomMessage,
)
from ..utils import parse_iso_ms

COMPACTION_SUMMARY_PREFIX = """The conversation history before this point was compacted into the following summary:

<summary>
"""

COMPACTION_SUMMARY_SUFFIX = """
</summary>"""

BRANCH_SUMMARY_PREFIX = """The following is a summary of a branch that this conversation came back from:

<summary>
"""

BRANCH_SUMMARY_SUFFIX = """</summary>"""


def bash_execution_to_text(msg: BashExecutionMessage) -> str:
    """把 bash 执行记录渲染为回放文本。"""
    text = f"Ran `{msg.get('command')}`\n"
    if msg.get("output"):
        text += f"```\n{msg['output']}\n```"
    else:
        text += "(no output)"
    if msg.get("cancelled"):
        text += "\n\n(command cancelled)"
    elif msg.get("exitCode") is not None and msg.get("exitCode") != 0:
        text += f"\n\nCommand exited with code {msg.get('exitCode')}"
    if msg.get("truncated") and msg.get("fullOutputPath"):
        text += f"\n\n[Output truncated. Full output: {msg.get('fullOutputPath')}]"
    return text


def create_branch_summary_message(
    summary: str, from_id: str, timestamp: str
) -> BranchSummaryMessage:
    """构造分支摘要消息。"""
    return {
        "role": "branchSummary",
        "summary": summary,
        "fromId": from_id,
        "timestamp": parse_iso_ms(timestamp),
    }


def create_compaction_summary_message(
    summary: str,
    tokens_before: int,
    timestamp: str,
) -> CompactionSummaryMessage:
    """构造压缩摘要消息。"""
    return {
        "role": "compactionSummary",
        "summary": summary,
        "tokensBefore": tokens_before,
        "timestamp": parse_iso_ms(timestamp),
    }


def create_custom_message(
    custom_type: str,
    content: str | list[TextContent | ImageContent],
    display: bool,
    details: Any,
    timestamp: str,
) -> CustomMessage:
    """构造扩展消息。"""
    return {
        "role": "custom",
        "customType": custom_type,
        "content": content,
        "display": display,
        "details": details,
        "timestamp": parse_iso_ms(timestamp),
    }


def _user_text_message(text: str, timestamp: Any) -> Message:
    """把渲染后的 app 消息文本包装成发往上游的 ``user`` 消息。"""
    return {
        "role": "user",
        "content": [{"type": "text", "text": text}],
        "timestamp": timestamp,
    }


def convert_to_llm(messages: list[AgentMessage]) -> list[Message]:
    """把 app 消息转换为 LLM 消息，丢弃非 LLM 角色的消息。"""
    converted: list[Message] = []
    for message in messages:
        role = message.get("role")
        if role == "bashExecution":
            if message.get("excludeFromContext"):
                continue
            converted.append(
                _user_text_message(
                    bash_execution_to_text(cast(BashExecutionMessage, message)),
                    message.get("timestamp"),
                )
            )
        elif role == "custom":
            raw_content = cast(CustomMessage, message).get("content")
            content: str | list[TextContent | ImageContent]
            if isinstance(raw_content, str):
                content = [{"type": "text", "text": raw_content}]
            elif raw_content is not None:
                content = cast(Any, raw_content)
            else:
                content = []
            converted.append(
                cast(
                    Message,
                    {
                        "role": "user",
                        "content": content,
                        "timestamp": message.get("timestamp"),
                    },
                )
            )
        elif role == "branchSummary":
            converted.append(
                _user_text_message(
                    BRANCH_SUMMARY_PREFIX
                    + (message.get("summary") or "")
                    + BRANCH_SUMMARY_SUFFIX,
                    message.get("timestamp"),
                )
            )
        elif role == "compactionSummary":
            converted.append(
                _user_text_message(
                    COMPACTION_SUMMARY_PREFIX
                    + (message.get("summary") or "")
                    + COMPACTION_SUMMARY_SUFFIX,
                    message.get("timestamp"),
                )
            )
        elif role in ("system", "user", "assistant", "toolResult"):
            converted.append(cast(Message, message))
    return converted

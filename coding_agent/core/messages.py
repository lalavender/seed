"""Coding-agent custom messages + LLM conversion."""

from datetime import UTC, datetime
from typing import Any, TypedDict, cast

from agent.types import AgentMessage

COMPACTION_SUMMARY_PREFIX = """The conversation history before this point was compacted into the following summary:

<summary>
"""

COMPACTION_SUMMARY_SUFFIX = """
</summary>"""

BRANCH_SUMMARY_PREFIX = """The following is a summary of a branch that this conversation came back from:

<summary>
"""

BRANCH_SUMMARY_SUFFIX = """</summary>"""


class BashExecutionMessage(TypedDict, total=False):
    """Message type for bash executions via the ``!`` command."""

    role: str  # "bashExecution"
    command: str
    output: str
    exitCode: int
    cancelled: bool
    truncated: bool
    fullOutputPath: str
    timestamp: int
    excludeFromContext: bool


class CustomMessage(TypedDict, total=False):
    """Message type for extension-injected messages via ``sendMessage()``."""

    role: str  # "custom"
    customType: str
    content: str | list[dict[str, Any]]
    display: bool
    details: Any
    timestamp: int


class BranchSummaryMessage(TypedDict, total=False):
    role: str  # "branchSummary"
    summary: str
    fromId: str
    timestamp: int


class CompactionSummaryMessage(TypedDict, total=False):
    role: str  # "compactionSummary"
    summary: str
    tokensBefore: int
    timestamp: int


def _parse_timestamp(timestamp: str) -> int:
    """``new Date(timestamp).getTime()`` for an ISO-8601 string."""
    value = timestamp
    if isinstance(value, (int, float)):
        return int(value)
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return 0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp() * 1000)


def bash_execution_to_text(msg: BashExecutionMessage) -> str:
    """Convert a BashExecutionMessage to user message text for LLM context."""
    text = f"Ran `{msg.get('command')}`\n"
    output = msg.get("output")
    if output:
        text += f"```\n{output}\n```"
    else:
        text += "(no output)"
    if msg.get("cancelled"):
        text += "\n\n(command cancelled)"
    else:
        exit_code = msg.get("exitCode")
        if exit_code is not None and exit_code != 0:
            text += f"\n\nCommand exited with code {exit_code}"
    full_output_path = msg.get("fullOutputPath")
    if msg.get("truncated") and full_output_path:
        text += f"\n\n[Output truncated. Full output: {full_output_path}]"
    return text


def create_branch_summary_message(
    summary: str, from_id: str, timestamp: str
) -> BranchSummaryMessage:
    return BranchSummaryMessage(
        role="branchSummary",
        summary=summary,
        fromId=from_id,
        timestamp=_parse_timestamp(timestamp),
    )


def create_compaction_summary_message(
    summary: str, tokens_before: int, timestamp: str
) -> CompactionSummaryMessage:
    return CompactionSummaryMessage(
        role="compactionSummary",
        summary=summary,
        tokensBefore=tokens_before,
        timestamp=_parse_timestamp(timestamp),
    )


def create_custom_message(
    custom_type: str,
    content: str | list[dict[str, Any]],
    display: bool,
    details: Any | None,
    timestamp: str,
) -> CustomMessage:
    """Convert a ``CustomMessageEntry`` to ``AgentMessage`` format."""
    return CustomMessage(
        role="custom",
        customType=custom_type,
        content=content,
        display=display,
        details=details,
        timestamp=_parse_timestamp(timestamp),
    )


def convert_to_llm(messages: list[AgentMessage]) -> list[dict[str, Any]]:
    """Transform ``AgentMessages`` (including custom types) to LLM-compatible messages.

    Used by the agent's ``transformToLlm`` option (prompt calls and queued
    messages), compaction's ``generateSummary``, and extensions/tools.
    """
    result: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        if role == "bashExecution":
            # Skip messages excluded from context (!! prefix)
            if message.get("excludeFromContext"):
                continue
            result.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            # role 分支已保证运行时类型，检查器无法从 .get 收窄。
                            "text": bash_execution_to_text(
                                cast(BashExecutionMessage, message)
                            ),
                        }
                    ],
                    "timestamp": message.get("timestamp"),
                }
            )
        elif role == "custom":
            content = message.get("content")
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            result.append(
                {
                    "role": "user",
                    "content": content,
                    "timestamp": message.get("timestamp"),
                }
            )
        elif role == "branchSummary":
            result.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": BRANCH_SUMMARY_PREFIX
                            + str(message.get("summary"))
                            + BRANCH_SUMMARY_SUFFIX,
                        }
                    ],
                    "timestamp": message.get("timestamp"),
                }
            )
        elif role == "compactionSummary":
            result.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": COMPACTION_SUMMARY_PREFIX
                            + str(message.get("summary"))
                            + COMPACTION_SUMMARY_SUFFIX,
                        }
                    ],
                    "timestamp": message.get("timestamp"),
                }
            )
        elif role in ("user", "assistant", "toolResult"):
            # 这些 TypedDict 在运行时就是 dict，上方 role 分支已完成判别。
            result.append(cast(dict[str, Any], message))
        # Any other role is dropped (the source's exhaustive-check default).
    return result

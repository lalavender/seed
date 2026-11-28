"""转录辅助函数。"""

import json
from collections.abc import Sequence
from typing import Any, Literal, TypedDict, cast

from ..types import (
    Context,
    Message,
    SystemMessage,
    Tool,
    ToolReference,
    TranscriptContext,
)
from .text import content_text, get_system_message_text

type TranscriptMessages = Sequence[Any]


class ToolStateChanges(TypedDict):
    toolsAdded: list[Tool]
    toolsRemoved: list[ToolReference]


type TranscriptToolSupport = Literal["none", "additions", "changes"]


class TranscriptTools(TypedDict):
    # Tools sent in the top-level request field.
    requestTools: list[Tool]
    # Number of leading system messages whose tool changes `requestTools` already
    # holds. Every later system message carries its own tool changes in place.
    foldedSystemMessages: int


def create_initial_system_message(
    system_prompt: str | None, tools: list[Tool] | None
) -> SystemMessage | None:
    """Build the leading system message for a prompt and tool set.

    Returns None when both are empty, so an empty transcript stays empty.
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
        message["toolsAdded"] = cast("list[Tool]", tools)
    return message


def normalize_context(context: Context) -> TranscriptContext:
    """Fold ``Context.systemPrompt`` and ``Context.tools`` into a leading system message.

    This is the only entry point that produces a :class:`TranscriptContext`; every
    provider-facing function expects the result.
    """
    initial_message = create_initial_system_message(
        context.get("systemPrompt"), context.get("tools")
    )
    messages = (
        [initial_message, *context["messages"]]
        if initial_message
        else context["messages"]
    )
    return cast("TranscriptContext", {"messages": messages})


def _is_system_message(message: Any) -> bool:
    return bool(message["role"] == "system")


def get_initial_system_message(messages: TranscriptMessages) -> SystemMessage | None:
    """Return the leading system message, if the transcript starts with one."""
    first = messages[0] if messages else None
    return cast("SystemMessage", first) if first and _is_system_message(first) else None


def without_initial_system_message(messages: list[Message]) -> list[Message]:
    """Drop the leading system message for APIs that carry the prompt outside the message list."""
    return messages[1:] if get_initial_system_message(messages) else messages


def get_current_tools(messages: TranscriptMessages) -> list[Tool]:
    """Resolve the tools available after applying every transcript delta in order."""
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
    """Replay every system message into one leading system message with the current prompt and tools."""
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


def get_current_system_prompt(messages: TranscriptMessages) -> str:
    """Render the current system prompt text after replaying every system message."""
    message = get_current_system_message(messages)
    return get_system_message_text(message) if message else ""


def collapse_system_messages(context: TranscriptContext) -> TranscriptContext:
    """Rebuild the transcript for APIs without mid-conversation system messages."""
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
    """Keep later system messages in place when the model accepts them; otherwise collapse them."""
    return (
        context
        if supports_mid_convo_system_messages
        else collapse_system_messages(context)
    )


def to_tool_declaration(tool: Tool) -> Tool:
    """Strip executable and display-only fields from a tool before comparison or persistence."""
    declaration: Tool = {
        "name": tool["name"],
        "description": tool["description"],
        "parameters": json.loads(json.dumps(tool["parameters"])),
    }
    if (constrained_sampling_value := tool.get("constrainedSampling")) is not None:
        declaration["constrainedSampling"] = constrained_sampling_value
    return declaration


def declarations_equal(left: Tool, right: Tool) -> bool:
    """Whether two tools declare the same interface to the model.

    Both sides go through :func:`toToolDeclaration` first: its JSON round-trip drops
    schema metadata and ``None`` fields, and builds both objects with the same key
    order, so comparing the serialized declarations is exact.
    """
    return json.dumps(to_tool_declaration(left), sort_keys=True) == json.dumps(
        to_tool_declaration(right), sort_keys=True
    )


def get_tool_state_changes(
    previous: list[Tool], current: list[Tool]
) -> ToolStateChanges:
    """Compare two complete tool states. A changed definition is a removal followed by an addition."""
    previous_tools = {tool["name"]: tool for tool in previous}
    current_tools = {tool["name"]: tool for tool in current}
    return {
        "toolsAdded": [
            to_tool_declaration(tool)
            for tool in current
            if tool["name"] not in previous_tools
            or not declarations_equal(previous_tools[tool["name"]], tool)
        ],
        "toolsRemoved": [
            {"name": tool["name"]}
            for tool in previous
            if tool["name"] not in current_tools
            or not declarations_equal(tool, current_tools[tool["name"]])
        ],
    }


def get_declared_tools(messages: TranscriptMessages) -> list[Tool]:
    """Every definition referenced by transcript tool state, in first-declaration order."""
    definitions: dict[str, Tool] = {}
    for message in messages:
        if not _is_system_message(message):
            continue
        for tool in message.get("toolsAdded") or []:
            definitions[tool["name"]] = tool
    return list(definitions.values())


def has_tool_redefinitions(messages: TranscriptMessages) -> bool:
    """Whether a tool name was declared twice with different definitions.

    A transport that can only reference previously declared tools by name cannot
    replay such a history.

    Deprecated upstream; kept for API compatibility.
    """
    declared: dict[str, Tool] = {}
    for message in messages:
        if not _is_system_message(message):
            continue
        for tool in message.get("toolsAdded") or []:
            previous = declared.get(tool["name"])
            if previous is not None and not declarations_equal(previous, tool):
                return True
            declared[tool["name"]] = tool
    return False


def has_non_additive_tool_changes(messages: TranscriptMessages) -> bool:
    """Whether tool history contains a removal or same-name redeclaration."""
    return (
        _find_last_non_additive_tool_change(
            [m for m in messages if _is_system_message(m)]
        )
        >= 0
    )


def _find_last_non_additive_tool_change(system_messages: Sequence[Any]) -> int:
    """Index of the last system message with a removal or same-name redeclaration, or -1."""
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
    """Split tool declarations between the top-level request field and in-place changes."""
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

"""Cross-provider message normalization: unsupported images are downgraded to
placeholder text, thinking from another model is dropped, tool-call IDs are
normalized per provider, and orphaned tool calls get synthetic error results.
"""

import time
from collections.abc import Callable, Sequence
from typing import Any, TypedDict, cast

from ...types import (
    Api,
    AssistantMessage,
    ImageContent,
    Message,
    Model,
    TextContent,
    ToolCall,
    ToolResultMessage,
)

NON_VISION_USER_IMAGE_PLACEHOLDER = "(image omitted: model does not support images)"
NON_VISION_TOOL_IMAGE_PLACEHOLDER = (
    "(tool image omitted: model does not support images)"
)
ERROR_TOOL_IMAGE_PLACEHOLDER = "(image attached after the tool results)"


class SplitErrorToolResult(TypedDict):
    """An error tool result split into a text-only result and images to send after the results."""

    # The result content with each run of images replaced by a note.
    content: list[TextContent]
    # Text naming the tool call, to send before `images`.
    caption: str
    images: list[ImageContent]


def split_error_tool_result_images(
    msg: ToolResultMessage,
) -> SplitErrorToolResult | None:
    """Split the images out of an error tool result.

    Some APIs reject images in error results (Anthropic, and Claude on Bedrock).
    Send the returned content as the tool result and the caption and images after
    all tool results of the turn, in the same user message.
    """
    if not msg.get("isError"):
        return None
    images: list[ImageContent] = [
        block for block in msg["content"] if block["type"] == "image"
    ]
    if not images:
        return None
    return {
        "content": _replace_images_with_placeholder(
            msg["content"], ERROR_TOOL_IMAGE_PLACEHOLDER
        ),
        "caption": f"Images from the error result of tool call {msg['toolCallId']} ({msg['toolName']}):",
        "images": images,
    }


def _replace_images_with_placeholder(
    content: Sequence[Any], placeholder: str
) -> list[TextContent]:
    result: list[TextContent] = []
    previous_was_placeholder = False

    for block in content:
        if block["type"] == "image":
            if not previous_was_placeholder:
                result.append({"type": "text", "text": placeholder})
            previous_was_placeholder = True
            continue

        result.append(cast("TextContent", block))
        previous_was_placeholder = block["text"] == placeholder

    return result


def _downgrade_unsupported_images(
    messages: Sequence[Any], model: Model[Api]
) -> list[Any]:
    if "image" in model["input"]:
        return list(messages)

    downgraded: list[Any] = []
    for msg in messages:
        if msg["role"] == "user" and isinstance(msg["content"], list):
            downgraded.append(
                {
                    **msg,
                    "content": _replace_images_with_placeholder(
                        msg["content"], NON_VISION_USER_IMAGE_PLACEHOLDER
                    ),
                }
            )
        elif msg["role"] == "toolResult":
            downgraded.append(
                {
                    **msg,
                    "content": _replace_images_with_placeholder(
                        msg["content"], NON_VISION_TOOL_IMAGE_PLACEHOLDER
                    ),
                }
            )
        else:
            downgraded.append(msg)
    return downgraded


def transform_messages(
    messages: Sequence[Message],
    model: Model[Api],
    normalize_tool_call_id: Callable[[str, Model[Api], AssistantMessage], str]
    | None = None,
) -> list[Message]:
    """Normalize a transcript for one provider request."""
    tool_call_id_map: dict[str, str] = {}

    # Normalize null/undefined content from untyped callers so downstream code can
    # rely on the type contract.
    normalized_messages: list[Any] = [
        {**msg, "content": []} if msg.get("content") is None else msg
        for msg in messages
    ]
    image_aware_messages = _downgrade_unsupported_images(normalized_messages, model)

    transformed: list[Any] = []
    for msg in image_aware_messages:
        if msg["role"] in ("system", "user"):
            transformed.append(msg)
            continue

        if msg["role"] == "toolResult":
            normalized_id = tool_call_id_map.get(msg["toolCallId"])
            if normalized_id and normalized_id != msg["toolCallId"]:
                transformed.append({**msg, "toolCallId": normalized_id})
            else:
                transformed.append(msg)
            continue

        if msg["role"] == "assistant":
            assistant_msg: AssistantMessage = msg
            is_same_model = (
                assistant_msg["provider"] == model["provider"]
                and assistant_msg["api"] == model["api"]
                and assistant_msg["model"] == model["id"]
            )

            content: list[Any] = []
            for block in assistant_msg["content"]:
                if block["type"] == "thinking":
                    # Thinking from another model is dropped: signatures and encrypted
                    # reasoning are only valid for the model that produced them.
                    if not is_same_model:
                        continue
                    # Keep redacted and signed blocks even when the text is empty
                    # (OpenAI encrypted reasoning); they are needed for replay.
                    if block.get("redacted") or block.get("thinkingSignature"):
                        content.append(block)
                        continue
                    if not block["thinking"] or not block["thinking"].strip():
                        continue
                    content.append(block)
                    continue

                if block["type"] == "text":
                    content.append(
                        block
                        if is_same_model
                        else {"type": "text", "text": block["text"]}
                    )
                    continue

                if block["type"] == "toolCall":
                    tool_call: ToolCall = block
                    normalized_tool_call = tool_call

                    if not is_same_model and tool_call.get("thoughtSignature"):
                        normalized_tool_call = dict(tool_call)  # type: ignore[assignment]
                        normalized_tool_call.pop("thoughtSignature", None)

                    if not is_same_model and normalize_tool_call_id is not None:
                        normalized_id = normalize_tool_call_id(
                            tool_call["id"], model, assistant_msg
                        )
                        if normalized_id != tool_call["id"]:
                            tool_call_id_map[tool_call["id"]] = normalized_id
                            normalized_tool_call = {
                                **normalized_tool_call,
                                "id": normalized_id,
                            }

                    content.append(normalized_tool_call)
                    continue

                content.append(block)

            transformed.append({**assistant_msg, "content": content})
            continue

        transformed.append(msg)

    # Second pass: insert synthetic empty tool results for orphaned tool calls.
    result: list[Any] = []
    pending_tool_calls: list[ToolCall] = []
    existing_tool_result_ids: set[str] = set()
    # System messages are transparent to tool-call accounting: one that lands
    # between a tool call and its results is held back and emitted after them.
    held_system_messages: list[Any] = []

    def close_pending_tool_calls() -> None:
        nonlocal pending_tool_calls, existing_tool_result_ids
        if pending_tool_calls:
            result.extend(
                {
                    "role": "toolResult",
                    "toolCallId": tool_call["id"],
                    "toolName": tool_call["name"],
                    "content": [{"type": "text", "text": "No result provided"}],
                    "isError": True,
                    "timestamp": int(time.time() * 1000),
                }
                for tool_call in pending_tool_calls
                if tool_call["id"] not in existing_tool_result_ids
            )
            pending_tool_calls = []
            existing_tool_result_ids = set()
        result.extend(held_system_messages)
        held_system_messages.clear()

    for msg in transformed:
        if msg["role"] == "assistant":
            close_pending_tool_calls()

            # Skip errored/aborted assistant messages entirely: incomplete turns
            # must not be replayed (partial reasoning, incomplete tool calls).
            assistant_msg = msg
            if assistant_msg["stopReason"] in ("error", "aborted"):
                continue

            tool_calls = [
                block
                for block in assistant_msg["content"]
                if block["type"] == "toolCall"
            ]
            if tool_calls:
                pending_tool_calls = tool_calls
                existing_tool_result_ids = set()

            result.append(msg)
        elif msg["role"] == "toolResult":
            existing_tool_result_ids.add(msg["toolCallId"])
            result.append(msg)
        elif msg["role"] == "system":
            if pending_tool_calls:
                held_system_messages.append(msg)
            else:
                result.append(msg)
        elif msg["role"] == "user":
            # A new user turn interrupts tool flow - insert synthetic results.
            close_pending_tool_calls()
            result.append(msg)
        else:
            result.append(msg)

    close_pending_tool_calls()
    return cast("list[Message]", result)

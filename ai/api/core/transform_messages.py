"""跨 provider 消息归一化：不支持的图片降级为占位文本，其他模型的 thinking 被丢弃，工具调用 ID 按 provider 归一化，孤立的工具调用获得合成错误结果。"""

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
    """错误工具结果拆分为纯文本结果和要在结果之后发送的图片。"""

    # 结果内容，其中每段连续图片替换为一条提示。
    content: list[TextContent]
    # 说明该工具调用的文本，在 `images` 之前发送。
    caption: str
    images: list[ImageContent]


def split_error_tool_result_images(
    msg: ToolResultMessage,
) -> SplitErrorToolResult | None:
    """从错误工具结果中拆出图片。

    有些 API 拒绝错误结果中的图片（Anthropic，以及 Bedrock 上的 Claude）。把返回的内容作为工具结果发送，并把说明和图片放在该轮所有工具结果之后、同一条 user 消息中。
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
    """为一次 provider 请求归一化对话记录。"""
    tool_call_id_map: dict[str, str] = {}

    # 归一化无类型调用方传来的内容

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
                    # 来自其他模型的 thinking 会被丢弃：签名和加密
                    # reasoning 只对生成它们的模型有效。
                    if not is_same_model:
                        continue
                    # 即使文本为空也保留 redacted 和带签名的块
                    # （OpenAI 加密 reasoning）；重放需要它们。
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

    # 第二遍：为孤立的工具调用插入合成的空工具结果。
    result: list[Any] = []
    pending_tool_calls: list[ToolCall] = []
    existing_tool_result_ids: set[str] = set()
    # system 消息对工具调用计数是透明的：落在工具调用和其结果之间的
    # system 消息会被暂存，并在结果之后发出。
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

            # 完全跳过出错/中止的 assistant 消息：不完整轮次
            # 不得重放（部分 reasoning、不完整工具调用）。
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
            # 新的 user 轮次会中断工具流程 - 插入合成结果。
            close_pending_tool_calls()
            result.append(msg)
        else:
            result.append(msg)

    close_pending_tool_calls()
    return cast("list[Message]", result)

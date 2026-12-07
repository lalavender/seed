"""OpenAI Responses 适配器（OpenAI、Azure、Codex）共享的消息/工具转换和响应流归一化."""

import asyncio
import json
from collections.abc import AsyncIterable, Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, TypedDict, cast

from ...model.cost import calculate_cost
from ...types import (
    AnyModel,
    Api,
    AssistantMessage,
    AssistantMessageEvent,
    ImageContent,
    Model,
    SystemMessage,
    TextContent,
    ThinkingContent,
    Tool,
    ToolCall,
    TranscriptContext,
    Usage,
)
from ...utils.async_utils import maybe_await
from ...utils.json_parsing import ToolCallArgumentsStream
from ...utils.streaming import AssistantMessageEventStream, create_assistant_output
from ...utils.text import (
    TranscriptToolSupport,
    get_system_message_text,
    render_system_message_update,
    resolve_transcript,
    resolve_transcript_tools,
    sanitize_surrogates,
    short_hash,
)
from ..constrained_sampling import (
    GrammarToolInputJsonBuffer,
    append_grammar_tool_input_json_delta,
    close_grammar_tool_input_json,
    get_grammar_tool_input,
    get_json_schema_tool_parameters,
    resolve_grammar_constrained_sampling,
    resolve_json_schema_strict_sampling,
)
from ..lifecycle import emit_stream_error, make_on_response
from ..retry import build_retry_options
from ..transform_messages import transform_messages
from ..transport import open_sse_stream, parse_sse_json

# =============================================================================
# 工具函数
# =============================================================================


def encode_text_signature_v1(id: str, phase: str | None = None) -> str:
    payload: dict[str, Any] = {"v": 1, "id": id}
    if phase:
        payload["phase"] = phase
    return json.dumps(payload, separators=(",", ":"))


def parse_text_signature(signature: str | None) -> dict[str, Any] | None:
    if not signature:
        return None
    if signature.startswith("{"):
        try:
            parsed = json.loads(signature)
        except ValueError:
            parsed = None
        if (
            isinstance(parsed, dict)
            and parsed.get("v") == 1
            and isinstance(parsed.get("id"), str)
        ):
            if parsed.get("phase") in ("commentary", "final_answer"):
                return {"id": parsed["id"], "phase": parsed["phase"]}
            return {"id": parsed["id"]}
    return {"id": signature}


def convert_tool_result_output(
    model: Model[Api], content: list[TextContent | ImageContent]
) -> str | list[dict[str, Any]]:
    """工具结果输出：字符串，或视觉模型的文本/图片片段."""
    text_result = "\n".join(
        block["text"] for block in content if block["type"] == "text"
    )
    images = [block for block in content if block["type"] == "image"]
    has_text = bool(text_result.strip())

    if not images or "image" not in model["input"]:
        if has_text:
            return sanitize_surrogates(text_result)
        return "(see attached image)" if images else "(no tool output)"

    output: list[dict[str, Any]] = []
    if has_text:
        output.append({"type": "input_text", "text": sanitize_surrogates(text_result)})
    output.extend(
        {
            "type": "input_image",
            "detail": "auto",
            "image_url": f"data:{image['mimeType']};base64,{image['data']}",
        }
        for image in images
    )
    return output


class OpenAIResponsesStreamOptions(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    onProviderStreamEvent: Callable[..., Any] | None
    serviceTier: str | None
    grammarToolInputProperties: dict[str, str]
    resolveServiceTier: Callable[[str | None, str | None], str | None]
    applyServiceTierPricing: Callable[[Usage, str | None], None]


class ConvertResponsesMessagesOptions(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    includeSystemPrompt: bool
    grammarToolInputProperties: dict[str, str]
    # 后续 system 消息是否原地发送；否则会折叠
    # 到开头的 prompt 中。
    supportsMidConvoSystemMessages: bool
    supportsAdditionalTools: bool
    supportsToolSearch: bool
    toolOptions: ConvertResponsesToolsOptions
    # 正在生成的回复的 effort。设置后，thinking 级别会以
    # configuration_update 项发送，而不是变化的 reasoning.effort。
    configurationUpdateEffort: str


class ConvertResponsesToolsOptions(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    strict: bool | None
    supportsStrictMode: bool
    supportsOpenAIGrammarTools: bool
    toolSearchResult: bool


# =============================================================================
# 消息转换
# =============================================================================


def get_responses_tool_support(
    options: dict[str, Any],
) -> TranscriptToolSupport:
    """Responses 传输如何表达工具变更.

    ``additional_tools`` 项会累积：后面的项添加工具并替换之前同名定义，但不能替换顶层工具或移除任何工具。因此每个工具都在 ``additional_tools`` 项中声明，移除则以文本通知。合成的工具搜索只能添加工具。没有会话中途 system 消息时，就没有可锚定的内容。
    """
    if options.get("supportsMidConvoSystemMessages") and options.get(
        "supportsAdditionalTools"
    ):
        return "changes"
    return "additions" if options.get("supportsToolSearch") else "none"


def render_incremental_tools_notice(unavailable: set[str]) -> str:
    notice = (
        "This is an incremental tools update. Previously declared tools remain available unless "
        "explicitly marked unavailable. A tool declared again here is available again, and its "
        "latest definition replaces the earlier one."
    )
    return (
        f"{notice}\nStill unavailable: {', '.join(unavailable)}."
        if unavailable
        else notice
    )


def render_tool_removal_notice(names: list[str]) -> str:
    return (
        "The following tools are no longer available. Do not call them:\n"
        + "\n".join(f"- {name}" for name in names)
    )


def convert_responses_messages(
    model: Model[Api],
    context: TranscriptContext,
    allowed_tool_call_providers: set[str],
    options: ConvertResponsesMessagesOptions | None = None,
) -> list[dict[str, Any]]:
    """把对话记录转换为 OpenAI Responses 输入项."""
    options = options or {}
    normalized_context = resolve_transcript(
        context, options.get("supportsMidConvoSystemMessages")
    )
    messages: list[dict[str, Any]] = []

    def normalize_id_part(part: str) -> str:
        sanitized = "".join(
            char if (char.isalnum() or char in "_-") else "_" for char in part
        )
        normalized = sanitized[:64] if len(sanitized) > 64 else sanitized
        return normalized.rstrip("_")

    def build_foreign_responses_item_id(item_id: str) -> str:
        normalized = f"fc_{short_hash(item_id)}"
        return normalized[:64] if len(normalized) > 64 else normalized

    def normalize_tool_call_id(
        id: str, _target_model: Model[Api], source: AssistantMessage
    ) -> str:
        if model["provider"] not in allowed_tool_call_providers:
            return normalize_id_part(id)
        if "|" not in id:
            return normalize_id_part(id)
        call_id, item_id = id.split("|", 1)
        normalized_call_id = normalize_id_part(call_id)
        is_foreign_tool_call = (
            source["provider"] != model["provider"] or source["api"] != model["api"]
        )
        normalized_item_id = (
            build_foreign_responses_item_id(item_id)
            if is_foreign_tool_call
            else normalize_id_part(item_id)
        )
        # Responses API 要求 item id 以 "fc" 开头。
        if not normalized_item_id.startswith("fc_"):
            normalized_item_id = normalize_id_part(f"fc_{normalized_item_id}")
        return f"{normalized_call_id}|{normalized_item_id}"

    transformed_messages: list[Any] = transform_messages(
        normalized_context["messages"],
        cast("Model[Any]", model),
        normalize_tool_call_id,
    )
    tool_support = get_responses_tool_support(dict(options))
    transcript_tools = resolve_transcript_tools(
        normalized_context["messages"], tool_support
    )
    declared_additional_tools = {"value": False}
    # 已宣布移除且此后未再声明的工具。
    unavailable_tools: set[str] = set()
    tool_options = options.get("toolOptions") or {}

    compat = model.get("compat") or {}
    instruction_role = (
        "developer"
        if model.get("reasoning") and compat.get("supportsDeveloperRole") is not False
        else "system"
    )

    def append_system_tool_additions(message: SystemMessage, seed: str) -> None:
        tools = message.get("toolsAdded") or []
        for tool in tools:
            unavailable_tools.discard(tool["name"])
        if not tools:
            return
        if tool_support == "changes":
            if declared_additional_tools["value"]:
                messages.append(
                    {
                        "role": instruction_role,
                        "content": render_incremental_tools_notice(unavailable_tools),
                    }
                )
            declared_additional_tools["value"] = True
            messages.append(
                {
                    "type": "additional_tools",
                    "role": "developer",
                    "tools": convert_responses_tools(tools, tool_options),
                }
            )
            return
        if tool_support != "additions":
            return
        names = [tool["name"] for tool in tools]
        call_id = f"pi_tool_load_{short_hash(f'{seed}:{",".join(names)}')}"
        messages.append(
            {
                "type": "tool_search_call",
                "call_id": call_id,
                "execution": "client",
                "status": "completed",
                "arguments": {"query": " ".join(names), "limit": len(names)},
            }
        )
        messages.append(
            {
                "type": "tool_search_output",
                "call_id": call_id,
                "execution": "client",
                "status": "completed",
                "tools": convert_responses_tools(
                    tools, {**tool_options, "toolSearchResult": True}
                ),
            }
        )

    include_initial_system_message = options.get("includeSystemPrompt", True)

    def push_configuration_update(effort: str) -> None:
        messages.append(
            {"type": "configuration_update", "reasoning": {"effort": effort}}
        )

    msg_index = 0
    source_index = 0
    system_index = 0
    grammar_props = options.get("grammarToolInputProperties") or {}
    configuration_update_effort = options.get("configurationUpdateEffort")

    for msg in transformed_messages:
        is_leading_system_message = source_index == 0 and msg["role"] == "system"
        source_index += 1

        if msg["role"] == "system":
            system_message: SystemMessage = msg
            # transformMessages 保持 system 消息的顺序，因此它们的位置
            # 与对话记录一致。
            anchors_tool_changes = (
                system_index >= transcript_tools["foldedSystemMessages"]
            )
            system_index += 1
            if anchors_tool_changes:
                append_system_tool_additions(system_message, f"system:{msg_index}")
            if not is_leading_system_message or include_initial_system_message:
                parts = [
                    get_system_message_text(system_message)
                    if is_leading_system_message
                    else render_system_message_update(system_message)
                ]
                if anchors_tool_changes:
                    # 重定义是移除加同名添加；
                    # 只有真正的移除才会被宣布。
                    added = {
                        tool["name"]
                        for tool in (system_message.get("toolsAdded") or [])
                    }
                    removed = [
                        tool["name"]
                        for tool in (system_message.get("toolsRemoved") or [])
                        if tool["name"] not in added
                    ]
                    if removed:
                        parts.append(render_tool_removal_notice(removed))
                    # 记录在本消息的添加之后，这些添加的通知先于
                    # 本次移除通知。
                    unavailable_tools.update(removed)
                text = "\n\n".join(part for part in parts if part)
                if text:
                    messages.append(
                        {"role": instruction_role, "content": sanitize_surrogates(text)}
                    )

        elif msg["role"] == "user":
            if isinstance(msg["content"], str):
                messages.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "input_text",
                                "text": sanitize_surrogates(msg["content"]),
                            }
                        ],
                    }
                )
            else:
                content: list[dict[str, Any]] = [
                    {"type": "input_text", "text": sanitize_surrogates(item["text"])}
                    if item["type"] == "text"
                    else {
                        "type": "input_image",
                        "detail": "auto",
                        "image_url": f"data:{item['mimeType']};base64,{item['data']}",
                    }
                    for item in msg["content"]
                ]
                if not content:
                    continue
                messages.append({"role": "user", "content": content})

        elif msg["role"] == "assistant":
            output: list[dict[str, Any]] = []
            assistant_msg: AssistantMessage = msg
            is_same_provider_and_api = (
                assistant_msg["provider"] == model["provider"]
                and assistant_msg["api"] == model["api"]
            )
            is_same_model = (
                is_same_provider_and_api and assistant_msg["model"] == model["id"]
            )
            is_different_model = (
                is_same_provider_and_api and assistant_msg["model"] != model["id"]
            )
            text_block_index = 0

            for block in msg["content"]:
                if block["type"] == "thinking":
                    signature = block.get("thinkingSignature")
                    if signature:
                        output.append(json.loads(signature))
                elif block["type"] == "text":
                    text_block: TextContent = block
                    parsed_signature = parse_text_signature(
                        text_block.get("textSignature")
                    )
                    fallback_message_id = (
                        f"msg_pi_{msg_index}"
                        if text_block_index == 0
                        else f"msg_pi_{msg_index}_{text_block_index}"
                    )
                    text_block_index += 1
                    # OpenAI 要求 id 最多 64 个字符。
                    msg_id = (parsed_signature or {}).get("id")
                    if not msg_id:
                        msg_id = fallback_message_id
                    elif len(msg_id) > 64:
                        msg_id = f"msg_{short_hash(msg_id)}"
                    output.append(
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": sanitize_surrogates(text_block["text"]),
                                    "annotations": [],
                                }
                            ],
                            "status": "completed",
                            "id": msg_id,
                            "phase": (parsed_signature or {}).get("phase"),
                        }
                    )
                elif block["type"] == "toolCall":
                    tool_call: ToolCall = block
                    call_id = tool_call["id"].split("|", 1)[0]
                    item_id_raw = (
                        tool_call["id"].split("|", 1)[1]
                        if "|" in tool_call["id"]
                        else None
                    )
                    custom_input_property = grammar_props.get(tool_call["name"])
                    item_id: str | None = item_id_raw

                    # 对不同模型的消息，丢弃 id 以避免配对
                    # 校验。也丢弃与重放 item 类型不匹配的 id：
                    # function_call id 必须是 fc_*，custom_tool_call 是 ctc_*。
                    item_id_prefix = "fc_" if custom_input_property is None else "ctc_"
                    if is_different_model or not (item_id or "").startswith(
                        item_id_prefix
                    ):
                        item_id = None

                    if custom_input_property is not None:
                        custom_call: dict[str, Any] = {
                            "type": "custom_tool_call",
                            "id": item_id,
                            "call_id": call_id,
                            "name": tool_call["name"],
                            "input": sanitize_surrogates(
                                get_grammar_tool_input(
                                    tool_call["name"],
                                    tool_call["arguments"],
                                    custom_input_property,
                                )
                            ),
                        }
                        if (
                            is_same_model
                            and (namespace_value := tool_call.get("namespace"))
                            is not None
                        ):
                            custom_call["namespace"] = namespace_value
                        output.append(custom_call)
                    else:
                        function_call: dict[str, Any] = {
                            "type": "function_call",
                            "id": item_id,
                            "call_id": call_id,
                            "name": tool_call["name"],
                            "arguments": json.dumps(
                                tool_call["arguments"],
                                separators=(",", ":"),
                                ensure_ascii=False,
                            ),
                        }
                        if (
                            is_same_model
                            and (namespace_value := tool_call.get("namespace"))
                            is not None
                        ):
                            function_call["namespace"] = namespace_value
                        output.append(function_call)

            if not output:
                continue
            if (
                configuration_update_effort is not None
                and is_same_model
                and (
                    provider_thinking_level := assistant_msg.get(
                        "providerThinkingLevel"
                    )
                )
                is not None
            ):
                push_configuration_update(provider_thinking_level)
            messages.extend(output)

        elif msg["role"] == "toolResult":
            call_id = msg["toolCallId"].split("|", 1)[0]
            tool_output = convert_tool_result_output(model, msg["content"])
            if msg["toolName"] in grammar_props:
                messages.append(
                    {
                        "type": "custom_tool_call_output",
                        "call_id": call_id,
                        "output": tool_output,
                    }
                )
            else:
                messages.append(
                    {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": tool_output,
                    }
                )

        if not is_leading_system_message:
            msg_index += 1

    if configuration_update_effort is not None:
        push_configuration_update(configuration_update_effort)

    return messages


# =============================================================================
# 工具转换
# =============================================================================


def convert_responses_tools(
    tools: list[Tool], options: ConvertResponsesToolsOptions | None = None
) -> list[dict[str, Any]]:
    options = options or {}
    default_strict = (
        options.get("strict") if options.get("strict") is not None else False
    )
    supports_strict_mode = options.get("supportsStrictMode", True)
    supports_open_ai_grammar_tools = options.get("supportsOpenAIGrammarTools", False)

    converted: list[dict[str, Any]] = []
    for tool in tools:
        grammar = resolve_grammar_constrained_sampling(
            tool, supports_open_ai_grammar_tools
        )
        if grammar is not None:
            custom_tool: dict[str, Any] = {
                "type": "custom",
                "name": tool["name"],
                "description": tool["description"],
                "format": {
                    "type": "grammar",
                    "syntax": grammar["format"],
                    "definition": grammar["definition"],
                },
            }
            if options.get("toolSearchResult"):
                custom_tool["defer_loading"] = True
            converted.append(custom_tool)
            continue

        constrained_strict = resolve_json_schema_strict_sampling(
            tool, supports_strict_mode
        )
        strict = (
            constrained_strict if constrained_strict is not None else default_strict
        )
        function_tool: dict[str, Any] = {
            "type": "function",
            "name": tool["name"],
            "description": tool["description"],
            "parameters": get_json_schema_tool_parameters(tool, strict is True),
        }
        if options.get("toolSearchResult"):
            function_tool["defer_loading"] = True
        if supports_strict_mode:
            function_tool["strict"] = strict
        converted.append(function_tool)
    return converted


# =============================================================================
# 流处理
# =============================================================================


class _Slot:
    """一个输出槽：thinking/text 块，或带流状态的工具调用."""

    __slots__ = ("block", "content_index", "input", "type")

    def __init__(
        self,
        type: Literal["thinking", "text", "toolCall"],
        block: dict[str, Any],
        content_index: int,
        input: dict[str, Any] | None = None,
    ) -> None:
        self.type = type
        self.block = block
        self.content_index = content_index
        self.input = input


def _custom_input(property_: str, initial_input: str) -> dict[str, Any]:
    buffer = GrammarToolInputJsonBuffer()
    return {
        "kind": "custom",
        "property": property_,
        "buffer": buffer,
        "unsent": append_grammar_tool_input_json_delta(buffer, property_, initial_input)
        or "",
    }


def _send_custom_input(
    block: dict[str, Any], input: dict[str, Any], json_delta: str | None
) -> str | None:
    block["arguments"] = {input["property"]: input["buffer"].input}
    if not input["unsent"]:
        return json_delta
    sent = input["unsent"] + (json_delta or "")
    input["unsent"] = ""
    return cast("str", sent)


def append_custom_input(
    block: dict[str, Any], input: dict[str, Any], delta: str
) -> str | None:
    """追加到流式 custom 工具输入；返回匹配的 JSON 片段."""
    return _send_custom_input(
        block,
        input,
        append_grammar_tool_input_json_delta(input["buffer"], input["property"], delta),
    )


def close_custom_input(
    block: dict[str, Any], input: dict[str, Any], final_input: str | None
) -> str | None:
    """用 provider 提供的完整输入关闭 custom 工具输入（如果提供了）."""
    return _send_custom_input(
        block,
        input,
        close_grammar_tool_input_json(input["buffer"], input["property"], final_input),
    )


def map_stop_reason(
    status: str | None, incomplete_reason: str | None = None
) -> dict[str, Any]:
    if not status:
        return {"stopReason": "stop"}
    if status == "completed":
        return {"stopReason": "stop"}
    if status == "incomplete":
        if incomplete_reason == "max_output_tokens":
            return {"stopReason": "length"}
        return {
            "stopReason": "error",
            "errorMessage": (
                f"Response incomplete: {incomplete_reason}"
                if incomplete_reason
                else "Response incomplete without a provider reason"
            ),
        }
    if status in ("failed", "cancelled"):
        return {"stopReason": "error"}
    if status in ("in_progress", "queued"):
        return {"stopReason": "stop"}
    raise RuntimeError(f"Unhandled stop reason: {status}")


async def process_responses_stream(
    openai_stream: AsyncIterable[dict[str, Any]],
    output: AssistantMessage,
    stream: AssistantMessageEventStream,
    model: Model[Api],
    options: OpenAIResponsesStreamOptions | None = None,
) -> None:
    """把 Responses 流事件归一化为 seed assistant 消息事件."""
    options = options or {}
    saw_terminal_response_event = False
    output_slots: dict[int, _Slot] = {}
    # 尚未收到 output_item.done 的工具调用。
    unfinished_tool_calls: set[int] = set()
    reasoning_blocks_by_id: dict[str, dict[str, Any]] = {}

    def apply_message_phase_stop_reason(item: dict[str, Any]) -> None:
        if item.get("type") == "message" and item.get("phase") == "final_answer":
            output["stopReason"] = "stop"

    def get_slot(output_index: int, type_: str) -> _Slot | None:
        slot = output_slots.get(output_index)
        return slot if slot is not None and slot.type == type_ else None

    def push_tool_call_delta(slot: _Slot, delta: str | None) -> None:
        if delta is None:
            return
        stream.push(
            cast(
                "AssistantMessageEvent",
                {
                    "type": "toolcall_delta",
                    "contentIndex": slot.content_index,
                    "delta": delta,
                    "partial": output,
                },
            )
        )

    def create_slot(output_index: int, item: dict[str, Any]) -> _Slot | None:
        item_type = item.get("type")
        if item_type == "reasoning":
            block: ThinkingContent = {"type": "thinking", "thinking": ""}
            output["content"].append(block)
            slot = _Slot(
                "thinking", cast("dict[str, Any]", block), len(output["content"]) - 1
            )
            output_slots[output_index] = slot
            stream.push(
                {
                    "type": "thinking_start",
                    "contentIndex": slot.content_index,
                    "partial": output,
                }
            )
            return slot
        if item_type == "message":
            apply_message_phase_stop_reason(item)
            text_block: TextContent = {"type": "text", "text": ""}
            output["content"].append(text_block)
            slot = _Slot(
                "text", cast("dict[str, Any]", text_block), len(output["content"]) - 1
            )
            output_slots[output_index] = slot
            stream.push(
                {
                    "type": "text_start",
                    "contentIndex": slot.content_index,
                    "partial": output,
                }
            )
            return slot
        if item_type in ("function_call", "custom_tool_call"):
            args = ToolCallArgumentsStream()
            input_: dict[str, Any]
            if item_type == "function_call":
                tool_call_block: dict[str, Any] = {
                    "type": "toolCall",
                    "id": f"{item.get('call_id')}|{item.get('id')}",
                    "name": item.get("name"),
                    "arguments": args.append(item["arguments"])
                    if item.get("arguments")
                    else {},
                }
                input_ = {"kind": "json", "arguments": args}
            else:
                input_property = (options.get("grammarToolInputProperties") or {}).get(
                    str(item.get("name") or ""), "input"
                )
                initial = item.get("input") or ""
                tool_call_block = {
                    "type": "toolCall",
                    "id": f"{item.get('call_id')}|{item.get('id')}",
                    "name": item.get("name"),
                    "arguments": {input_property: initial},
                }
                input_ = _custom_input(input_property, initial)
            if (namespace_value := item.get("namespace")) is not None:
                tool_call_block["namespace"] = namespace_value
            output["content"].append(cast("ToolCall", tool_call_block))
            unfinished_tool_calls.add(id(tool_call_block))
            slot = _Slot(
                "toolCall", tool_call_block, len(output["content"]) - 1, input_
            )
            output_slots[output_index] = slot
            stream.push(
                cast(
                    "AssistantMessageEvent",
                    {
                        "type": "toolcall_start",
                        "contentIndex": slot.content_index,
                        "partial": output,
                    },
                )
            )
            return slot
        return None

    def get_or_create_slot(output_index: int, item: dict[str, Any]) -> _Slot | None:
        return output_slots.get(output_index) or create_slot(output_index, item)

    def backfill_reasoning_signatures(response_output: list[dict[str, Any]]) -> None:
        # Azure OpenAI 可能从 response.output_item.done 中省略
        # reasoning.encrypted_content，只在最终响应中提供。
        for item in response_output:
            if item.get("type") != "reasoning" or not item.get("encrypted_content"):
                continue
            block = reasoning_blocks_by_id.get(item.get("id", ""))
            if block is None or not block.get("thinkingSignature"):
                continue
            stored_item = json.loads(block["thinkingSignature"])
            if isinstance(stored_item, dict) and stored_item.get("encrypted_content"):
                continue
            block["thinkingSignature"] = json.dumps(
                {**stored_item, "encrypted_content": item["encrypted_content"]},
                separators=(",", ":"),
            )

    def finalize_response(response: dict[str, Any] | None) -> None:
        nonlocal saw_terminal_response_event
        saw_terminal_response_event = True
        response = response or {}
        backfill_reasoning_signatures(response.get("output") or [])
        if id_value := response.get("id"):
            output["responseId"] = id_value
        usage = response.get("usage")
        if isinstance(usage, dict):
            input_details = usage.get("input_tokens_details") or {}
            cached_tokens = input_details.get("cached_tokens") or 0
            cache_write_tokens = input_details.get("cache_write_tokens") or 0
            output_details = usage.get("output_tokens_details") or {}
            output["usage"] = {
                # OpenAI 的 input_tokens 包含缓存读取和缓存写入 token。
                "input": max(
                    0,
                    (usage.get("input_tokens") or 0)
                    - cached_tokens
                    - cache_write_tokens,
                ),
                "output": usage.get("output_tokens") or 0,
                "cacheRead": cached_tokens,
                "cacheWrite": cache_write_tokens,
                "reasoning": output_details.get("reasoning_tokens") or 0,
                "totalTokens": usage.get("total_tokens") or 0,
                "cost": {
                    "input": 0,
                    "output": 0,
                    "cacheRead": 0,
                    "cacheWrite": 0,
                    "total": 0,
                },
            }
        calculate_cost(cast("AnyModel", model), output["usage"])
        apply_pricing = options.get("applyServiceTierPricing")
        if apply_pricing is not None:
            resolve_tier = options.get("resolveServiceTier")
            service_tier = (
                resolve_tier(response.get("service_tier"), options.get("serviceTier"))
                if resolve_tier is not None
                else response.get("service_tier") or options.get("serviceTier")
            )
            apply_pricing(output["usage"], service_tier)

        # 把状态映射为停止原因。对不完整响应，保留
        # provider 的具体原因，使截断和过滤保持区分。
        status = response.get("status")
        incomplete_details = response.get("incomplete_details") or {}
        incomplete_reason = (
            incomplete_details.get("reason")
            if isinstance(incomplete_details, dict)
            and isinstance(incomplete_details.get("reason"), str)
            else None
        )
        if isinstance(status, str):
            output["rawStopReason"] = (
                f"{status}.{incomplete_reason}" if incomplete_reason else status
            )
        mapped_stop = map_stop_reason(status, incomplete_reason)
        output["stopReason"] = mapped_stop["stopReason"]
        if mapped_stop.get("errorMessage") is None:
            output.pop("errorMessage", None)
        else:
            output["errorMessage"] = mapped_stop["errorMessage"]
        if (
            any(block["type"] == "toolCall" for block in output["content"])
            and output["stopReason"] == "stop"
        ):
            output["stopReason"] = "toolUse"

    async for event in openai_stream:
        on_provider_stream_event = options.get("onProviderStreamEvent")
        if on_provider_stream_event is not None:
            result = on_provider_stream_event(event, cast("Model[Any]", model))
            if hasattr(result, "__await__"):
                await result

        event_type = event.get("type")
        if event_type == "response.created":
            created_id = (event.get("response") or {}).get("id")
            if isinstance(created_id, str):
                output["responseId"] = created_id
        elif event_type == "response.output_item.added":
            create_slot(event["output_index"], event["item"])
        elif event_type == "response.reasoning_summary_text.delta":
            slot = get_slot(event["output_index"], "thinking")
            if slot is None:
                continue
            slot.block["thinking"] += event["delta"]
            stream.push(
                {
                    "type": "thinking_delta",
                    "contentIndex": slot.content_index,
                    "delta": event["delta"],
                    "partial": output,
                }
            )
        elif event_type == "response.reasoning_summary_part.done":
            slot = get_slot(event["output_index"], "thinking")
            if slot is None:
                continue
            slot.block["thinking"] += "\n\n"
            stream.push(
                {
                    "type": "thinking_delta",
                    "contentIndex": slot.content_index,
                    "delta": "\n\n",
                    "partial": output,
                }
            )
        elif event_type == "response.reasoning_text.delta":
            slot = get_slot(event["output_index"], "thinking")
            if slot is None:
                continue
            slot.block["thinking"] += event["delta"]
            stream.push(
                {
                    "type": "thinking_delta",
                    "contentIndex": slot.content_index,
                    "delta": event["delta"],
                    "partial": output,
                }
            )
        elif event_type in ("response.output_text.delta", "response.refusal.delta"):
            slot = get_slot(event["output_index"], "text")
            if slot is None:
                continue
            slot.block["text"] += event["delta"]
            stream.push(
                {
                    "type": "text_delta",
                    "contentIndex": slot.content_index,
                    "delta": event["delta"],
                    "partial": output,
                }
            )
        elif event_type == "response.function_call_arguments.delta":
            slot = get_slot(event["output_index"], "toolCall")
            if slot is None or slot.input is None or slot.input["kind"] != "json":
                continue
            slot.block["arguments"] = slot.input["arguments"].append(event["delta"])
            push_tool_call_delta(slot, event["delta"])
        elif event_type == "response.function_call_arguments.done":
            slot = get_slot(event["output_index"], "toolCall")
            if slot is None or slot.input is None or slot.input["kind"] != "json":
                continue
            replaced = slot.input["arguments"].replace(event.get("arguments") or "")
            slot.block["arguments"] = replaced["arguments"]
            if delta_value := replaced.get("delta"):
                push_tool_call_delta(slot, delta_value)
        elif event_type == "response.custom_tool_call_input.delta":
            slot = get_slot(event["output_index"], "toolCall")
            if slot is None or slot.input is None or slot.input["kind"] != "custom":
                continue
            push_tool_call_delta(
                slot, append_custom_input(slot.block, slot.input, event["delta"])
            )
        elif event_type == "response.custom_tool_call_input.done":
            slot = get_slot(event["output_index"], "toolCall")
            if slot is None or slot.input is None or slot.input["kind"] != "custom":
                continue
            push_tool_call_delta(
                slot, close_custom_input(slot.block, slot.input, event.get("input"))
            )
        elif event_type == "response.output_item.done":
            item = event["item"]
            apply_message_phase_stop_reason(item)
            slot = get_or_create_slot(event["output_index"], item)

            if (
                item.get("type") == "reasoning"
                and slot is not None
                and slot.type == "thinking"
            ):
                summary_text = "\n\n".join(
                    part.get("text", "") for part in (item.get("summary") or [])
                )
                content_text = "\n\n".join(
                    part.get("text", "") for part in (item.get("content") or [])
                )
                slot.block["thinking"] = (
                    summary_text or content_text or slot.block["thinking"]
                )
                slot.block["thinkingSignature"] = json.dumps(
                    item, separators=(",", ":")
                )
                reasoning_blocks_by_id[item.get("id", "")] = slot.block
                stream.push(
                    {
                        "type": "thinking_end",
                        "contentIndex": slot.content_index,
                        "content": slot.block["thinking"],
                        "partial": output,
                    }
                )
                output_slots.pop(event["output_index"], None)
            elif (
                item.get("type") == "message"
                and slot is not None
                and slot.type == "text"
            ):
                slot.block["text"] = (
                    "".join(
                        part.get("text", "")
                        if part.get("type") == "output_text"
                        else part.get("refusal", "")
                        for part in (item.get("content") or [])
                    )
                    or ""
                )
                slot.block["textSignature"] = encode_text_signature_v1(
                    item.get("id", ""), item.get("phase")
                )
                stream.push(
                    {
                        "type": "text_end",
                        "contentIndex": slot.content_index,
                        "content": slot.block["text"],
                        "partial": output,
                    }
                )
                output_slots.pop(event["output_index"], None)
            elif (
                item.get("type") == "function_call"
                and slot is not None
                and slot.type == "toolCall"
                and slot.input is not None
                and slot.input["kind"] == "json"
            ):
                if arguments_value := item.get("arguments"):
                    slot.input["arguments"].replace(arguments_value)
                slot.block.update(slot.input["arguments"].finish())
                if (namespace_value := item.get("namespace")) is not None:
                    slot.block["namespace"] = namespace_value
                unfinished_tool_calls.discard(id(slot.block))
                stream.push(
                    cast(
                        "AssistantMessageEvent",
                        {
                            "type": "toolcall_end",
                            "contentIndex": slot.content_index,
                            "toolCall": cast("ToolCall", slot.block),
                            "partial": output,
                        },
                    )
                )
                output_slots.pop(event["output_index"], None)
            elif (
                item.get("type") == "custom_tool_call"
                and slot is not None
                and slot.type == "toolCall"
                and slot.input is not None
                and slot.input["kind"] == "custom"
            ):
                push_tool_call_delta(
                    slot, close_custom_input(slot.block, slot.input, item.get("input"))
                )
                if (namespace_value := item.get("namespace")) is not None:
                    slot.block["namespace"] = namespace_value
                unfinished_tool_calls.discard(id(slot.block))
                stream.push(
                    cast(
                        "AssistantMessageEvent",
                        {
                            "type": "toolcall_end",
                            "contentIndex": slot.content_index,
                            "toolCall": cast("ToolCall", slot.block),
                            "partial": output,
                        },
                    )
                )
                output_slots.pop(event["output_index"], None)
        elif event_type in ("response.completed", "response.incomplete"):
            finalize_response(event.get("response"))
        elif event_type == "error":
            raise RuntimeError(
                f"Error Code {event.get('code')}: {event.get('message')}"
            )
        elif event_type == "response.failed":
            saw_terminal_response_event = True
            response = event.get("response") or {}
            failed_status = response.get("status")
            if isinstance(failed_status, str):
                output["rawStopReason"] = failed_status
            error = response.get("error")
            details = response.get("incomplete_details")
            if error:
                message = f"{error.get('code') or 'unknown'}: {error.get('message') or 'no message'}"
            elif details and details.get("reason"):
                message = f"incomplete: {details['reason']}"
            else:
                message = "Unknown error (no error details in response)"
            raise RuntimeError(message)

    if not saw_terminal_response_event:
        raise RuntimeError(
            "OpenAI Responses stream ended before a terminal response event"
        )
    # agent 会执行最终消息中的每个工具调用。拒绝转交
    # 那些 output_item.done 从未到达的调用。
    if output["stopReason"] == "toolUse":
        for block in output["content"]:
            if block["type"] == "toolCall" and id(block) in unfinished_tool_calls:
                raise RuntimeError(
                    "OpenAI Responses stream completed with an unfinished tool call: "
                    f"{block['name']} ({block['id']})"
                )


# ---------------------------------------------------------------------------
# 流执行
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ResponsesStreamProtocol:
    """两个 Responses 适配器的差异：API 名、错误文案和错误格式化."""

    api: Api
    pending_message: str
    format_error: Callable[[BaseException], str]


@dataclass(frozen=True)
class ResponsesRequest:
    """一次 Responses 请求的传输参数和流处理选项."""

    url: str
    headers: dict[str, str]
    params: dict[str, Any]
    process_options: OpenAIResponsesStreamOptions


type ResponsesPrepare = Callable[[AssistantMessage], Awaitable[ResponsesRequest]]


def stream_responses(
    model: Model[Any],
    options: Mapping[str, Any] | None,
    protocol: ResponsesStreamProtocol,
    prepare: ResponsesPrepare,
) -> AssistantMessageEventStream:
    """创建 Responses 事件流；适配器只提供传输参数准备函数."""
    options = options or {}
    event_stream = AssistantMessageEventStream()

    async def run() -> None:
        output = create_assistant_output(model, protocol.api)
        try:
            request = await prepare(output)
            on_payload = options.get("onPayload")
            params = request.params
            if on_payload is not None:
                next_params = await maybe_await(on_payload(params, model))
                if next_params is not None:
                    params = next_params

            retry_options = build_retry_options(options)
            opened_stream = await open_sse_stream(
                request.url,
                headers=request.headers,
                json_body=params,
                signal=options.get("signal"),
                timeout_ms=options.get("timeoutMs"),
                on_response=make_on_response(model, options),
                retry_options=retry_options,
            )
            event_stream.push({"type": "start", "partial": cast("Any", output)})
            await process_responses_stream(
                parse_sse_json(opened_stream),
                output,
                event_stream,
                model,
                request.process_options,
            )

            signal = options.get("signal")
            if signal is not None and signal.aborted:
                raise RuntimeError("Request was aborted")
            if output["stopReason"] == "pending":
                raise RuntimeError(protocol.pending_message)
            if output["stopReason"] in ("aborted", "error"):
                raise RuntimeError(
                    output.get("errorMessage") or "An unknown error occurred"
                )

            event_stream.push(
                {
                    "type": "done",
                    "reason": cast("Any", output["stopReason"]),
                    "message": output,
                }
            )
            event_stream.end()
        except Exception as error:  # noqa: BLE001 - 错误编码在流中
            emit_stream_error(
                event_stream,
                cast("Any", output),
                options,
                error,
                protocol.format_error,
            )

    asyncio.get_running_loop().create_task(run())
    return event_stream

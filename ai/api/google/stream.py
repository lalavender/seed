"""Google Gemini 与 Vertex 共用的请求构建、SSE 解析和 assistant 事件流."""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

from ...model.cost import calculate_cost
from ...model.thinking import clamp_thinking_level
from ...types import (
    AssistantMessageEvent,
    Model,
    SimpleStreamOptions,
    ThinkingBudgets,
    ToolCall,
    TranscriptContext,
    Usage,
)
from ...utils.async_utils import maybe_await as _maybe_await
from ...utils.http import format_provider_error, normalize_provider_error
from ...utils.streaming import AssistantMessageEventStream, create_assistant_output_dict
from ...utils.text import (
    collapse_system_messages,
    get_current_tools,
    get_initial_system_message,
    get_system_message_text,
    sanitize_surrogates,
)
from ..retry import build_retry_options
from ..simple_options import build_base_options
from ..transport import open_sse_stream, parse_sse_json
from .shared import (
    ResolvedGoogleThinkingLevel,
    convert_messages,
    convert_tools,
    get_disabled_google_thinking_config,
    is_thinking_part,
    map_stop_reason,
    resolve_google_function_calling_mode,
    resolve_google_thinking_level,
    retain_thought_signature,
    supports_google_strict_tool_sampling,
    to_google_sdk_thinking_level,
    to_google_thinking_level,
    uses_google_thinking_level,
)

type GoogleRequestFactory = Callable[
    [Model[Any], dict[str, Any]], Awaitable[tuple[str, dict[str, str]]]
]

# 用于生成唯一工具调用 ID 的计数器。
tool_call_counter = 0


@dataclass(frozen=True)
class GoogleProtocol:
    """同一流引擎下的 Gemini / Vertex 差异."""

    api: str
    error_label: str
    automatic_continuation: bool
    requires_api_key: bool = True


def build_params(
    model: Model[Any],
    context: TranscriptContext,
    options: dict[str, Any] | None,
    automatic_continuation: bool,
) -> dict[str, Any]:
    """构建 ``GenerateContentParameters`` 形状（包含 ``config``）."""
    options = options or {}
    contents = convert_messages(model, context)
    initial_system_message = get_initial_system_message(context["messages"])
    current_tools = get_current_tools(context["messages"])

    generation_config: dict[str, Any] = {}
    if (temperature_value := options.get("temperature")) is not None:
        generation_config["temperature"] = temperature_value
    if (max_tokens_value := options.get("maxTokens")) is not None:
        generation_config["maxOutputTokens"] = max_tokens_value

    supports_strict_mode = supports_google_strict_tool_sampling(model["id"])
    function_calling_mode = (
        resolve_google_function_calling_mode(
            current_tools, options.get("toolChoice"), supports_strict_mode
        )
        if current_tools
        else None
    )
    system_instruction = (
        get_system_message_text(initial_system_message)
        if initial_system_message
        else ""
    )

    config: dict[str, Any] = {}
    config.update(generation_config)
    if system_instruction:
        config["systemInstruction"] = sanitize_surrogates(system_instruction)
    if current_tools:
        config["tools"] = convert_tools(
            current_tools,
            use_parameters=False,
            supports_strict_mode=supports_strict_mode,
        )
    if function_calling_mode is not None:
        config["toolConfig"] = {
            "functionCallingConfig": {"mode": function_calling_mode}
        }
    if automatic_continuation:
        # 在评估 SDK 自动续接的影响前保持关闭。
        # CONTINUATION finish 会以 "length" 结束该轮。
        config["automaticContinuation"] = False

    thinking = options.get("thinking")
    if thinking and thinking.get("enabled") and model.get("reasoning"):
        thinking_config: dict[str, Any] = {"includeThoughts": True}
        thinking_level_value = thinking.get("level")
        thinking_budget_value = thinking.get("budgetTokens")
        if thinking_level_value is not None:
            thinking_config["thinkingLevel"] = to_google_sdk_thinking_level(
                thinking_level_value
            )
        elif thinking_budget_value is not None:
            thinking_config["thinkingBudget"] = thinking_budget_value
        config["thinkingConfig"] = thinking_config
    elif (
        model.get("reasoning") and thinking is not None and not thinking.get("enabled")
    ):
        config["thinkingConfig"] = get_disabled_google_thinking_config(model)

    signal = options.get("signal")
    if signal is not None and signal.aborted:
        raise RuntimeError("Request aborted")

    return {"model": model["id"], "contents": contents, "config": config}


def to_request_body(params: dict[str, Any]) -> dict[str, Any]:
    """把 ``GenerateContentParameters`` 转换为 REST 请求体."""
    config: dict[str, Any] = params.get("config") or {}
    body: dict[str, Any] = {"contents": params.get("contents") or []}
    if system_instruction_value := config.get("systemInstruction"):
        body["systemInstruction"] = {"parts": [{"text": system_instruction_value}]}
    if tools_value := config.get("tools"):
        body["tools"] = tools_value
    if (tool_config_value := config.get("toolConfig")) is not None:
        body["toolConfig"] = tool_config_value

    generation_config: dict[str, Any] = {}
    for key in ("temperature", "maxOutputTokens", "topP", "topK", "stopSequences"):
        if config.get(key) is not None:
            generation_config[key] = config[key]
    if (thinking_config_value := config.get("thinkingConfig")) is not None:
        generation_config["thinkingConfig"] = thinking_config_value
    if generation_config:
        body["generationConfig"] = generation_config
    return body


def get_google_budget(
    model: Model[Any],
    level: ResolvedGoogleThinkingLevel,
    custom_budgets: ThinkingBudgets | None = None,
) -> int:
    budget_value = custom_budgets.get(level) if custom_budgets is not None else None
    if budget_value is not None:
        return int(budget_value or 0)

    if "2.5-pro" in model["id"]:
        return {"minimal": 128, "low": 2048, "medium": 8192, "high": 32768}[level]
    if "2.5-flash-lite" in model["id"]:
        return {"minimal": 512, "low": 2048, "medium": 8192, "high": 24576}[level]
    if "2.5-flash" in model["id"]:
        return {"minimal": 128, "low": 2048, "medium": 8192, "high": 24576}[level]
    return -1


def stream(
    model: Model[Any],
    context: TranscriptContext,
    options: dict[str, Any] | None,
    protocol: GoogleProtocol,
    request_for: GoogleRequestFactory,
) -> AssistantMessageEventStream:
    """流式传输 Gemini 响应."""
    options = options or {}
    event_stream = AssistantMessageEventStream()
    normalized_context = collapse_system_messages(context)

    async def run() -> None:
        global tool_call_counter

        output = create_assistant_output_dict(model, protocol.api)
        try:
            params = build_params(
                model,
                normalized_context,
                options,
                protocol.automatic_continuation,
            )
            on_payload = options.get("onPayload")
            if on_payload is not None:
                next_params = await _maybe_await(on_payload(params, model))
                if next_params is not None:
                    params = next_params

            retry_options = build_retry_options(options)

            url, headers = await request_for(model, options)
            on_response = options.get("onResponse")

            def opened(status: int, response_headers: dict[str, str]) -> None:
                if on_response is not None:
                    on_response(
                        {"status": status, "headers": response_headers},
                        model,
                    )

            opened_stream = await open_sse_stream(
                url,
                headers=headers,
                json_body=to_request_body(params),
                signal=options.get("signal"),
                timeout_ms=options.get("timeoutMs"),
                on_response=opened,
                retry_options=retry_options,
            )

            event_stream.push({"type": "start", "partial": cast("Any", output)})
            current_block: dict[str, Any] | None = None
            blocks: list[Any] = output["content"]

            def block_index() -> int:
                return len(blocks) - 1

            async for chunk in parse_sse_json(opened_stream):
                on_provider_stream_event = options.get("onProviderStreamEvent")
                if on_provider_stream_event is not None:
                    await _maybe_await(on_provider_stream_event(chunk, model))

                # ``responseId`` 是标识每次响应的输出字段；
                # 保留流中第一个非空值。
                if not output.get("responseId") and chunk.get("responseId"):
                    output["responseId"] = chunk["responseId"]
                candidates = chunk.get("candidates")
                candidate = (
                    candidates[0]
                    if isinstance(candidates, list) and candidates
                    else None
                )
                if isinstance(candidate, dict):
                    content = candidate.get("content")
                    parts = content.get("parts") if isinstance(content, dict) else None
                    for part in parts if isinstance(parts, list) else []:
                        if not isinstance(part, dict):
                            continue
                        if part.get("text") is not None:
                            is_thinking = is_thinking_part(part)
                            if (
                                current_block is None
                                or (is_thinking and current_block["type"] != "thinking")
                                or (not is_thinking and current_block["type"] != "text")
                            ):
                                if current_block is not None:
                                    if current_block["type"] == "text":
                                        event_stream.push(
                                            {
                                                "type": "text_end",
                                                "contentIndex": len(blocks) - 1,
                                                "content": current_block["text"],
                                                "partial": cast("Any", output),
                                            }
                                        )
                                    else:
                                        event_stream.push(
                                            {
                                                "type": "thinking_end",
                                                "contentIndex": block_index(),
                                                "content": current_block["thinking"],
                                                "partial": cast("Any", output),
                                            }
                                        )
                                if is_thinking:
                                    current_block = {"type": "thinking", "thinking": ""}
                                    blocks.append(current_block)
                                    event_stream.push(
                                        {
                                            "type": "thinking_start",
                                            "contentIndex": block_index(),
                                            "partial": cast("Any", output),
                                        }
                                    )
                                else:
                                    current_block = {"type": "text", "text": ""}
                                    blocks.append(current_block)
                                    event_stream.push(
                                        {
                                            "type": "text_start",
                                            "contentIndex": block_index(),
                                            "partial": cast("Any", output),
                                        }
                                    )
                            if current_block["type"] == "thinking":
                                current_block["thinking"] += part["text"]
                                signature = retain_thought_signature(
                                    current_block.get("thinkingSignature"),
                                    part.get("thoughtSignature"),
                                )
                                if signature is not None:
                                    current_block["thinkingSignature"] = signature
                                event_stream.push(
                                    {
                                        "type": "thinking_delta",
                                        "contentIndex": block_index(),
                                        "delta": part["text"],
                                        "partial": cast("Any", output),
                                    }
                                )
                            else:
                                current_block["text"] += part["text"]
                                signature = retain_thought_signature(
                                    current_block.get("textSignature"),
                                    part.get("thoughtSignature"),
                                )
                                if signature is not None:
                                    current_block["textSignature"] = signature
                                event_stream.push(
                                    {
                                        "type": "text_delta",
                                        "contentIndex": block_index(),
                                        "delta": part["text"],
                                        "partial": cast("Any", output),
                                    }
                                )

                        function_call = part.get("functionCall")
                        if isinstance(function_call, dict):
                            if current_block is not None:
                                if current_block["type"] == "text":
                                    event_stream.push(
                                        {
                                            "type": "text_end",
                                            "contentIndex": block_index(),
                                            "content": current_block["text"],
                                            "partial": cast("Any", output),
                                        }
                                    )
                                else:
                                    event_stream.push(
                                        {
                                            "type": "thinking_end",
                                            "contentIndex": block_index(),
                                            "content": current_block["thinking"],
                                            "partial": cast("Any", output),
                                        }
                                    )
                                current_block = None

                            # 未提供 ID 或 ID 重复时生成唯一 ID。
                            provided_id = function_call.get("id")
                            needs_new_id = not provided_id or any(
                                block["type"] == "toolCall"
                                and block["id"] == provided_id
                                for block in output["content"]
                            )
                            # TS 适配器只在生成 ID 时递增。
                            if needs_new_id:
                                tool_call_counter += 1
                                tool_call_id = (
                                    f"{function_call.get('name')}_"
                                    f"{int(time.time() * 1000)}_{tool_call_counter}"
                                )
                            else:
                                tool_call_id = cast("str", provided_id)
                            tool_call: dict[str, Any] = {
                                "type": "toolCall",
                                "id": tool_call_id,
                                "name": function_call.get("name") or "",
                                "arguments": function_call.get("args") or {},
                            }
                            if thought_signature_value := part.get("thoughtSignature"):
                                tool_call["thoughtSignature"] = thought_signature_value

                            output["content"].append(tool_call)
                            event_stream.push(
                                cast(
                                    "AssistantMessageEvent",
                                    {
                                        "type": "toolcall_start",
                                        "contentIndex": block_index(),
                                        "partial": cast("Any", output),
                                    },
                                )
                            )
                            event_stream.push(
                                cast(
                                    "AssistantMessageEvent",
                                    {
                                        "type": "toolcall_delta",
                                        "contentIndex": block_index(),
                                        "delta": json.dumps(
                                            tool_call["arguments"],
                                            separators=(",", ":"),
                                            ensure_ascii=False,
                                        ),
                                        "partial": cast("Any", output),
                                    },
                                )
                            )
                            event_stream.push(
                                cast(
                                    "AssistantMessageEvent",
                                    {
                                        "type": "toolcall_end",
                                        "contentIndex": block_index(),
                                        "toolCall": cast("ToolCall", tool_call),
                                        "partial": cast("Any", output),
                                    },
                                )
                            )

                    finish_reason = candidate.get("finishReason")
                    if finish_reason:
                        output["rawStopReason"] = finish_reason
                        output["stopReason"] = map_stop_reason(finish_reason)
                        if (
                            any(
                                block["type"] == "toolCall"
                                for block in output["content"]
                            )
                            and output["stopReason"] == "stop"
                        ):
                            output["stopReason"] = "toolUse"

                usage_metadata = chunk.get("usageMetadata")
                if isinstance(usage_metadata, dict):
                    prompt_tokens = usage_metadata.get("promptTokenCount") or 0
                    cached_tokens = usage_metadata.get("cachedContentTokenCount") or 0
                    candidates_tokens = usage_metadata.get("candidatesTokenCount") or 0
                    thoughts_tokens = usage_metadata.get("thoughtsTokenCount") or 0
                    output["usage"] = {
                        "input": prompt_tokens - cached_tokens,
                        "output": candidates_tokens + thoughts_tokens,
                        "cacheRead": cached_tokens,
                        "cacheWrite": 0,
                        "reasoning": thoughts_tokens,
                        "totalTokens": usage_metadata.get("totalTokenCount") or 0,
                        "cost": {
                            "input": 0,
                            "output": 0,
                            "cacheRead": 0,
                            "cacheWrite": 0,
                            "total": 0,
                        },
                    }
                    calculate_cost(cast("Any", model), cast("Usage", output["usage"]))

            if current_block is not None:
                if current_block["type"] == "text":
                    event_stream.push(
                        {
                            "type": "text_end",
                            "contentIndex": block_index(),
                            "content": current_block["text"],
                            "partial": cast("Any", output),
                        }
                    )
                else:
                    event_stream.push(
                        {
                            "type": "thinking_end",
                            "contentIndex": block_index(),
                            "content": current_block["thinking"],
                            "partial": cast("Any", output),
                        }
                    )

            signal = options.get("signal")
            if signal is not None and signal.aborted:
                raise RuntimeError("Request was aborted")
            if output["stopReason"] == "pending":
                raise RuntimeError(
                    f"{protocol.error_label} stream ended without a finish reason"
                )
            if output["stopReason"] in ("aborted", "error"):
                error_message = (
                    f"Provider stopped with: {output['rawStopReason']}"
                    if output.get("rawStopReason")
                    else "An unknown error occurred"
                )
                raise RuntimeError(error_message)

            event_stream.push(
                {
                    "type": "done",
                    "reason": cast("Any", output["stopReason"]),
                    "message": cast("Any", output),
                }
            )
            event_stream.end()
        except Exception as error:  # noqa: BLE001 - 像 TS 版本一样编码在流中
            signal = options.get("signal")
            output["stopReason"] = (
                "aborted" if signal is not None and signal.aborted else "error"
            )
            output["errorMessage"] = format_provider_error(
                normalize_provider_error(error)
            )
            event_stream.push(
                {
                    "type": "error",
                    "reason": "aborted"
                    if output["stopReason"] == "aborted"
                    else "error",
                    "error": cast("Any", output),
                }
            )
            event_stream.end()

    asyncio.get_running_loop().create_task(run())
    return event_stream


def stream_simple(
    model: Model[Any],
    context: TranscriptContext,
    options: SimpleStreamOptions | None,
    protocol: GoogleProtocol,
    request_for: GoogleRequestFactory,
) -> AssistantMessageEventStream:
    options = options or {}
    if protocol.requires_api_key and not options.get("apiKey"):
        raise RuntimeError(f"No API key for provider: {model['provider']}")

    base: dict[str, Any] = {
        **build_base_options(model, context, options),
        "toolChoice": options.get("toolChoice"),
    }
    reasoning = options.get("reasoning")
    if not reasoning:
        base["thinking"] = {"enabled": False}
        return stream(model, context, base, protocol, request_for)

    clamped_reasoning = clamp_thinking_level(model, reasoning)
    if clamped_reasoning == "off":
        base["thinking"] = {"enabled": False}
        return stream(model, context, base, protocol, request_for)
    resolved_level = resolve_google_thinking_level(model, clamped_reasoning)

    if uses_google_thinking_level(model):
        base["thinking"] = {
            "enabled": True,
            "level": to_google_thinking_level(resolved_level),
        }
        return stream(model, context, base, protocol, request_for)

    base["thinking"] = {
        "enabled": True,
        "budgetTokens": get_google_budget(
            model, resolved_level, options.get("thinkingBudgets")
        ),
    }
    return stream(model, context, base, protocol, request_for)

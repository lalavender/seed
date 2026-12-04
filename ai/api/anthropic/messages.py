"""Anthropic Messages API 流式入口。"""

import asyncio
import time
from typing import Any, Literal, cast

from ...model.cost import calculate_cost
from ...types import (
    AnyModel,
    AssistantMessageEvent,
    Model,
    SimpleStreamOptions,
    ToolCall,
    TranscriptContext,
)
from ...utils.async_utils import maybe_await as _maybe_await
from ...utils.diagnostics import append_assistant_message_diagnostic
from ...utils.http import with_cause_detail
from ...utils.json_parsing import ToolCallArgumentsStream
from ...utils.model_support import (
    OpenRouterUsageAccounting,
    apply_open_router_reported_cost,
    is_open_router_model,
)
from ...utils.streaming import AssistantMessageEventStream, create_assistant_output_dict
from ...utils.text import get_current_tools, resolve_transcript
from ..openai.github_copilot_headers import (
    build_copilot_dynamic_headers,
    has_copilot_vision_input,
)
from ..openai.strict_tool_limits import (
    has_exceeded_strict_tool_limits,
    is_strict_tool_limit_error_message,
    mark_strict_tool_limits_exceeded,
)
from ..retry import build_retry_options
from ..simple_options import (
    adjust_max_tokens_for_thinking,
    build_base_options,
    clamp_max_tokens_to_context,
)
from ..transport import HttpStatusError, open_line_stream
from .client import assert_request_auth, create_client, get_anthropic_federation
from .convert import (
    build_params,
    from_claude_code_name,
    get_anthropic_compat,
    map_stop_reason,
    map_thinking_level_to_effort,
    resolve_cache_retention,
)
from .shared import AnthropicOptions
from .threads import (
    PreparedThreadRequest,
    _api_error_message,
    _api_error_type,
    prepare_thread_request,
    record_thread_reply,
    send_thread_request,
)
from .transport import iterate_anthropic_events


def stream(
    model: Model[Literal["anthropic-messages"]],
    context: TranscriptContext,
    options: AnthropicOptions | None = None,
) -> AssistantMessageEventStream:
    """通过 Anthropic Messages API 流式传输 Claude 消息。"""
    options = options or {}
    event_stream = AssistantMessageEventStream()
    compat = get_anthropic_compat(model)
    normalized_context = resolve_transcript(
        context, compat["supportsMidConvoSystemMessages"]
    )
    current_tools = get_current_tools(normalized_context["messages"])

    async def run() -> None:
        output = create_assistant_output_dict(model, "anthropic-messages")
        try:
            usage_model = model
            input_transformations: list[dict[str, Any]] | None = None
            cache_retention = resolve_cache_retention(
                options.get("cacheRetention"), options.get("env")
            )
            cache_session_id = (
                options.get("sessionId") if cache_retention != "none" else None
            )
            thread_session_id = (
                cache_session_id if compat["supportsMessageThreads"] else None
            )

            api_key = options.get("apiKey")
            federation = get_anthropic_federation(
                model, api_key, options.get("headers"), options.get("env")
            )
            if federation is not None:
                raise RuntimeError(
                    "Anthropic workload identity federation requires the Anthropic SDK, which this "
                    "port does not use. Provide an API key or an Authorization header instead."
                )
            assert_request_auth(model["provider"], api_key, options.get("headers"))

            dynamic_headers: dict[str, str] | None = None
            if model["provider"] == "github-copilot":
                dynamic_headers = build_copilot_dynamic_headers(
                    {
                        "messages": normalized_context["messages"],
                        "hasImages": has_copilot_vision_input(
                            normalized_context["messages"]
                        ),
                    }
                )
            client = create_client(
                model,
                api_key,
                options.get("headers"),
                dynamic_headers,
                cache_session_id,
                options.get("identity"),
            )
            is_o_auth = client.is_o_auth_token

            retry_options = build_retry_options(options)

            url = client.base_url.rstrip("/") + "/messages"
            base_headers = {**client.headers, "anthropic-version": "2023-06-01"}
            if client.is_o_auth_token and client.base_url:
                base_headers.setdefault("Authorization", f"Bearer {api_key}")
            elif "x-api-key" not in {key.lower() for key in base_headers} and api_key:
                base_headers["x-api-key"] = api_key

            async def send(body: dict[str, Any]) -> Any:
                headers = {**base_headers, "content-type": "application/json"}
                betas = body.get("betas")
                if betas:
                    headers["anthropic-beta"] = ",".join(betas)
                return await open_line_stream(
                    url,
                    headers=headers,
                    json_body=body,
                    signal=options.get("signal"),
                    timeout_ms=options.get("timeoutMs"),
                    retry_options=retry_options,
                )

            disable_preferred_strict_tools = has_exceeded_strict_tool_limits(
                options.get("sessionId")
            )
            opened: Any = None
            params: dict[str, Any] = {}
            thread: PreparedThreadRequest | None = None
            while True:
                signal = options.get("signal")
                if signal is not None:
                    signal.throw_if_aborted()
                built = build_params(
                    model,
                    normalized_context,
                    is_o_auth,
                    options,
                    {
                        "disablePreferredStrictTools": disable_preferred_strict_tools,
                        "messageThreads": thread_session_id is not None,
                    },
                )
                if built["providerThinkingLevel"]:
                    output["providerThinkingLevel"] = built["providerThinkingLevel"]
                params = built["params"]
                on_payload = options.get("onPayload")
                if on_payload is not None:
                    next_params = await _maybe_await(
                        on_payload(params, cast("Model[Any]", model))
                    )
                    if next_params is not None:
                        params = {**next_params, "stream": True}
                prepared = (
                    prepare_thread_request(model, thread_session_id, params)
                    if thread_session_id is not None
                    and options.get("disableContinuation") is not True
                    else None
                )
                try:
                    if prepared is not None:
                        sent = await send_thread_request(
                            prepared, params, send, output, options.get("signal")
                        )
                        opened = sent["response"]
                        thread = sent["thread"]
                    else:
                        opened = await send(params)
                        thread = None
                    break
                except Exception as error:
                    signal = options.get("signal")
                    if (
                        (signal is not None and signal.aborted)
                        or disable_preferred_strict_tools
                        or not built["hasPreferredStrictTools"]
                        or not isinstance(error, HttpStatusError)
                        or error.status != 400
                        or _api_error_type(error) != "invalid_request_error"
                        or not is_strict_tool_limit_error_message(
                            _api_error_message(error)
                        )
                    ):
                        raise
                    disable_preferred_strict_tools = True
                    mark_strict_tool_limits_exceeded(options.get("sessionId"))
                    append_assistant_message_diagnostic(
                        output,
                        {
                            "type": "anthropic_strict_tools_fallback",
                            "timestamp": int(time.time() * 1000),
                            "error": {"message": _api_error_message(error)},
                            "details": {"reason": "strict_tool_limits_exceeded"},
                        },
                    )

            event_stream.push({"type": "start", "partial": cast("Any", output)})

            # 按 Anthropic 块索引保存的流状态，不挂在内容块上，
            # 因此不会进入 partial 结果。
            open_blocks: dict[int, dict[str, Any]] = {}

            def open_block(anthropic_index: int) -> dict[str, Any] | None:
                open_ = open_blocks.get(anthropic_index)
                if open_ is None:
                    return None
                return {
                    **open_,
                    "block": output["content"][open_["contentIndex"]],
                }

            async for event in iterate_anthropic_events(opened, options.get("signal")):
                on_provider_stream_event = options.get("onProviderStreamEvent")
                if on_provider_stream_event is not None:
                    await _maybe_await(
                        on_provider_stream_event(event, cast("Model[Any]", model))
                    )

                event_type = event.get("type")
                if event_type == "message_start":
                    message = event.get("message") or {}
                    output["responseId"] = message.get("id")
                    transformations = message.get("input_transformations")
                    if isinstance(transformations, list):
                        input_transformations = transformations
                    response_model = message.get("model")
                    if response_model and response_model != model["id"]:
                        output["responseModel"] = response_model
                    compat_raw: dict[str, Any] = model.get("compat") or {}
                    fallback_cost = (
                        next(
                            (
                                fallback["cost"]
                                for fallback in (
                                    compat_raw.get("allowedFallbackModels") or []
                                )
                                if fallback.get("provider") == model["provider"]
                                and fallback.get("model") == response_model
                            ),
                            None,
                        )
                        if response_model != model["id"]
                        else None
                    )
                    usage_model = (
                        {**model, "id": str(response_model), "cost": fallback_cost}
                        if fallback_cost
                        else model
                    )
                    usage = message.get("usage") or {}
                    output["usage"]["input"] = usage.get("input_tokens") or 0
                    output["usage"]["output"] = usage.get("output_tokens") or 0
                    output["usage"]["cacheRead"] = (
                        usage.get("cache_read_input_tokens") or 0
                    )
                    output["usage"]["cacheWrite"] = (
                        usage.get("cache_creation_input_tokens") or 0
                    )
                    output["usage"]["cacheWrite1h"] = (
                        usage.get("cache_creation") or {}
                    ).get("ephemeral_1h_input_tokens") or 0
                    # Anthropic 不提供 total_tokens，由各分量计算。
                    output["usage"]["totalTokens"] = (
                        output["usage"]["input"]
                        + output["usage"]["output"]
                        + output["usage"]["cacheRead"]
                        + output["usage"]["cacheWrite"]
                    )
                    calculate_cost(cast("AnyModel", usage_model), output["usage"])
                elif event_type == "content_block_start":
                    block = event.get("content_block") or {}
                    block_type = block.get("type")
                    if block_type == "fallback":
                        if output["content"]:
                            raise RuntimeError(
                                "Anthropic performed an unsupported mid-output model fallback"
                            )
                        continue
                    if block_type == "text":
                        output["content"].append(
                            {"type": "text", "text": block.get("text") or ""}
                        )
                        open_blocks[event["index"]] = {
                            "contentIndex": len(output["content"]) - 1
                        }
                        event_stream.push(
                            {
                                "type": "text_start",
                                "contentIndex": len(output["content"]) - 1,
                                "partial": cast("Any", output),
                            }
                        )
                    elif block_type == "thinking":
                        output["content"].append(
                            {
                                "type": "thinking",
                                "thinking": block.get("thinking") or "",
                                "thinkingSignature": block.get("signature") or "",
                            }
                        )
                        open_blocks[event["index"]] = {
                            "contentIndex": len(output["content"]) - 1
                        }
                        event_stream.push(
                            {
                                "type": "thinking_start",
                                "contentIndex": len(output["content"]) - 1,
                                "partial": cast("Any", output),
                            }
                        )
                    elif block_type == "redacted_thinking":
                        output["content"].append(
                            {
                                "type": "thinking",
                                "thinking": "[Reasoning redacted]",
                                "thinkingSignature": block.get("data"),
                                "redacted": True,
                            }
                        )
                        open_blocks[event["index"]] = {
                            "contentIndex": len(output["content"]) - 1
                        }
                        event_stream.push(
                            {
                                "type": "thinking_start",
                                "contentIndex": len(output["content"]) - 1,
                                "partial": cast("Any", output),
                            }
                        )
                    elif block_type == "tool_use":
                        output["content"].append(
                            {
                                "type": "toolCall",
                                "id": block.get("id"),
                                "name": from_claude_code_name(
                                    block.get("name") or "", current_tools
                                )
                                if is_o_auth
                                else block.get("name"),
                                "arguments": block.get("input") or {},
                            }
                        )
                        open_blocks[event["index"]] = {
                            "contentIndex": len(output["content"]) - 1,
                            "arguments": ToolCallArgumentsStream(),
                        }
                        event_stream.push(
                            cast(
                                "AssistantMessageEvent",
                                {
                                    "type": "toolcall_start",
                                    "contentIndex": len(output["content"]) - 1,
                                    "partial": cast("Any", output),
                                },
                            )
                        )
                elif event_type == "content_block_delta":
                    open_ = open_block(event["index"])
                    delta = event.get("delta") or {}
                    delta_type = delta.get("type")
                    if delta_type == "text_delta":
                        if open_ is not None and open_["block"]["type"] == "text":
                            open_["block"]["text"] += delta.get("text") or ""
                            event_stream.push(
                                {
                                    "type": "text_delta",
                                    "contentIndex": open_["contentIndex"],
                                    "delta": delta.get("text") or "",
                                    "partial": cast("Any", output),
                                }
                            )
                    elif delta_type == "thinking_delta":
                        if open_ is not None and open_["block"]["type"] == "thinking":
                            open_["block"]["thinking"] += delta.get("thinking") or ""
                            event_stream.push(
                                {
                                    "type": "thinking_delta",
                                    "contentIndex": open_["contentIndex"],
                                    "delta": delta.get("thinking") or "",
                                    "partial": cast("Any", output),
                                }
                            )
                    elif delta_type == "input_json_delta":
                        if (
                            open_ is not None
                            and open_["block"]["type"] == "toolCall"
                            and open_.get("arguments") is not None
                        ):
                            open_["block"]["arguments"] = open_["arguments"].append(
                                delta.get("partial_json") or ""
                            )
                            event_stream.push(
                                cast(
                                    "AssistantMessageEvent",
                                    {
                                        "type": "toolcall_delta",
                                        "contentIndex": open_["contentIndex"],
                                        "delta": delta.get("partial_json") or "",
                                        "partial": cast("Any", output),
                                    },
                                )
                            )
                    elif (
                        delta_type == "signature_delta"
                        and open_ is not None
                        and open_["block"]["type"] == "thinking"
                    ):
                        open_["block"]["thinkingSignature"] = (
                            open_["block"].get("thinkingSignature") or ""
                        ) + (delta.get("signature") or "")
                elif event_type == "content_block_stop":
                    open_ = open_block(event["index"])
                    open_blocks.pop(event["index"], None)
                    if open_ is not None:
                        block = open_["block"]
                        content_index = open_["contentIndex"]
                        if block["type"] == "text":
                            event_stream.push(
                                {
                                    "type": "text_end",
                                    "contentIndex": content_index,
                                    "content": block["text"],
                                    "partial": cast("Any", output),
                                }
                            )
                        elif block["type"] == "thinking":
                            event_stream.push(
                                {
                                    "type": "thinking_end",
                                    "contentIndex": content_index,
                                    "content": block["thinking"],
                                    "partial": cast("Any", output),
                                }
                            )
                        elif (
                            block["type"] == "toolCall"
                            and open_.get("arguments") is not None
                        ):
                            block.update(open_["arguments"].finish())
                            event_stream.push(
                                cast(
                                    "AssistantMessageEvent",
                                    {
                                        "type": "toolcall_end",
                                        "contentIndex": content_index,
                                        "toolCall": cast("ToolCall", block),
                                        "partial": cast("Any", output),
                                    },
                                )
                            )
                elif event_type == "message_delta":
                    transformations = event.get("input_transformations")
                    if isinstance(transformations, list):
                        input_transformations = transformations
                    delta = event.get("delta") or {}
                    if stop_reason_value := delta.get("stop_reason"):
                        output["rawStopReason"] = stop_reason_value
                        stop_reason_result = map_stop_reason(
                            delta["stop_reason"], delta.get("stop_details")
                        )
                        output["stopReason"] = stop_reason_result["stopReason"]
                        if error_message_value := stop_reason_result.get(
                            "errorMessage"
                        ):
                            output["errorMessage"] = error_message_value
                    # 仅在字段存在（非 null）时更新 usage。保留
                    # message_start 中的 input_tokens，以防代理省略它。
                    usage = event.get("usage")
                    if isinstance(usage, dict):
                        if (
                            input_tokens_value := usage.get("input_tokens")
                        ) is not None:
                            output["usage"]["input"] = input_tokens_value
                        if (
                            output_tokens_value := usage.get("output_tokens")
                        ) is not None:
                            output["usage"]["output"] = output_tokens_value
                        if usage.get("cache_read_input_tokens") is not None:
                            output["usage"]["cacheRead"] = usage[
                                "cache_read_input_tokens"
                            ]
                        if usage.get("cache_creation_input_tokens") is not None:
                            output["usage"]["cacheWrite"] = usage[
                                "cache_creation_input_tokens"
                            ]
                        cache_creation = usage.get("cache_creation") or {}
                        if cache_creation.get("ephemeral_1h_input_tokens") is not None:
                            output["usage"]["cacheWrite1h"] = cache_creation[
                                "ephemeral_1h_input_tokens"
                            ]
                        thinking_tokens = (
                            usage.get("output_tokens_details") or {}
                        ).get("thinking_tokens")
                        if thinking_tokens is not None:
                            output["usage"]["reasoning"] = thinking_tokens
                    # Anthropic 不提供 total_tokens，由各分量计算。
                    output["usage"]["totalTokens"] = (
                        output["usage"]["input"]
                        + output["usage"]["output"]
                        + output["usage"]["cacheRead"]
                        + output["usage"]["cacheWrite"]
                    )
                    calculate_cost(cast("AnyModel", usage_model), output["usage"])
                    if (
                        is_open_router_model(cast("dict[str, Any]", model))
                        and usage is not None
                    ):
                        apply_open_router_reported_cost(
                            output["usage"], cast("OpenRouterUsageAccounting", usage)
                        )

            signal = options.get("signal")
            if signal is not None and signal.aborted:
                raise RuntimeError("Request was aborted")
            if output["stopReason"] == "pending":
                raise RuntimeError("Anthropic stream ended without a stop reason")
            if output["stopReason"] in ("aborted", "error"):
                raise RuntimeError(
                    output.get("errorMessage") or "An unknown error occurred"
                )
            if thread is not None:
                record_thread_reply(
                    model,
                    thread,
                    params,
                    output,
                    is_o_auth,
                    compat["allowEmptySignature"],
                )
            if input_transformations:
                append_assistant_message_diagnostic(
                    output,
                    {
                        "type": "anthropic_input_transformations",
                        "timestamp": int(time.time() * 1000),
                        "details": {
                            "transformations": [
                                {
                                    "type": transformation.get("type"),
                                    "path": transformation.get("path"),
                                    "reason": transformation.get("reason"),
                                }
                                for transformation in input_transformations
                            ]
                        },
                    },
                )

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
            output["errorMessage"] = with_cause_detail(error)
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
    model: Model[Literal["anthropic-messages"]],
    context: TranscriptContext,
    options: SimpleStreamOptions | None = None,
) -> AssistantMessageEventStream:
    """使用映射到 Anthropic thinking 选项的 seed thinking 级别进行流式传输。"""
    options = options or {}
    reasoning_value = options.get("reasoning")
    if (
        get_anthropic_federation(
            model, options.get("apiKey"), options.get("headers"), options.get("env")
        )
        is None
    ):
        assert_request_auth(
            model["provider"], options.get("apiKey"), options.get("headers")
        )

    base = cast(
        "AnthropicOptions",
        {
            **build_base_options(model, context, options, options.get("apiKey")),
            "toolChoice": options.get("toolChoice"),
        },
    )
    if not reasoning_value:
        base["thinkingEnabled"] = False
        return stream(model, context, base)

    compat_raw: dict[str, Any] = model.get("compat") or {}
    # 对自适应 thinking 模型：使用 effort 级别。对较旧模型：
    # 使用基于 budget 的 thinking。
    if compat_raw.get("forceAdaptiveThinking") is True:
        base["thinkingEnabled"] = True
        base["effort"] = map_thinking_level_to_effort(model, reasoning_value)
        return stream(model, context, base)

    # None 表示调用方未请求输出上限；让 helper 使用
    # 模型上限。不要强制转成 0，否则 thinking budget 会变成
    # 整个 max_tokens 值。
    adjusted = adjust_max_tokens_for_thinking(
        base.get("maxTokens"),
        model["maxTokens"],
        reasoning_value,
        options.get("thinkingBudgets"),
    )
    max_tokens = clamp_max_tokens_to_context(model, context, adjusted["maxTokens"])
    base["maxTokens"] = max_tokens
    base["thinkingEnabled"] = True
    base["thinkingBudgetTokens"] = min(
        adjusted["thinkingBudget"], max(0, max_tokens - 1024)
    )
    return stream(model, context, base)

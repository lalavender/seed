"""OpenAI Chat Completions 适配器：工具转换、usage 解析、停止原因映射、``convertMessages()``、``buildParams()`` 以及流式循环."""

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, NotRequired, TypedDict, cast

from ...model.cost import calculate_cost
from ...model.thinking import clamp_thinking_level
from ...types import (
    AnyModel,
    AssistantMessageEvent,
    CacheRetention,
    Model,
    ProviderHeaders,
    SimpleStreamOptions,
    StreamOptions,
    ThinkingBudgets,
    ThinkingLevel,
    Tool,
    ToolCall,
    TranscriptContext,
    Usage,
)
from ...utils.async_utils import maybe_await as _maybe_await
from ...utils.http import (
    format_provider_error,
    normalize_provider_error,
    safe_json_stringify,
)
from ...utils.identity import ClientIdentity, get_identity_headers
from ...utils.json_parsing import ToolCallArgumentsStream
from ...utils.model_support import (
    OpenRouterUsageAccounting,
    apply_open_router_reported_cost,
    is_open_router_model,
)
from ...utils.streaming import AssistantMessageEventStream, create_assistant_output
from ...utils.text import (
    TranscriptTools,
    get_declared_tools,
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
    create_grammar_tool_input_properties,
    get_grammar_tool_input,
    get_json_schema_tool_parameters,
    resolve_grammar_constrained_sampling,
    resolve_json_schema_strict_sampling,
)
from ..retry import build_retry_options
from ..simple_options import (
    build_base_options,
    clamp_thinking_budget_to_answer_room,
    resolve_sampling_params,
    thinking_budget_for_level,
)
from ..transform_messages import transform_messages
from ..transport import open_sse_stream, parse_sse_json
from .compat import (
    ResolvedOpenAICompletionsCompat,
    get_client_api_key,
    get_compat,
    resolve_cache_retention,
)
from .github_copilot_headers import (
    build_copilot_dynamic_headers,
    has_copilot_vision_input,
)
from .prompt_cache import clamp_open_ai_prompt_cache_key
from .reasoning_details import (
    append_open_ai_reasoning_detail,
    is_open_ai_completions_reasoning_field,
    is_open_ai_reasoning_detail,
    parse_legacy_encrypted_reasoning_detail,
    parse_open_ai_reasoning_details,
)


class ChatCompletionToolParam(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    type: Literal["function", "custom"]
    function: dict[str, Any]
    custom: dict[str, Any]


def convert_tools(
    tools: list[Tool], compat: ResolvedOpenAICompletionsCompat
) -> list[ChatCompletionToolParam]:
    """把 seed 工具转换为 OpenAI function 工具或 grammar（custom）工具."""
    converted: list[ChatCompletionToolParam] = []
    for tool in tools:
        grammar = resolve_grammar_constrained_sampling(
            tool, compat["supportsOpenAIGrammarTools"]
        )
        if grammar is not None:
            converted.append(
                {
                    "type": "custom",
                    "custom": {
                        "name": tool["name"],
                        "description": tool["description"],
                        "format": {
                            "type": "grammar",
                            "grammar": {
                                "syntax": grammar["format"],
                                "definition": grammar["definition"],
                            },
                        },
                    },
                }
            )
            continue

        strict = resolve_json_schema_strict_sampling(
            tool, compat["supportsStrictMode"] is not False
        )
        function: dict[str, Any] = {
            "name": tool["name"],
            "description": tool["description"],
            "parameters": get_json_schema_tool_parameters(tool, strict),
        }
        # 仅在 provider 支持时才包含 strict。有些 provider 会拒绝未知字段。
        if compat["supportsStrictMode"] is not False:
            function["strict"] = strict if strict is not None else False
        converted.append({"type": "function", "function": function})
    return converted


def parse_chunk_usage(
    raw_usage: dict[str, Any], model: Model[Literal["openai-completions"]]
) -> Usage:
    """把流式/非流式 OpenAI usage 解析为 seed usage，并附带目录成本.

    OpenAI/OpenRouter 把缓存读取放在 ``prompt_tokens_details.cached_tokens``，
    DeepSeek 放在 ``prompt_cache_hit_tokens``，Kimi 放在顶层
    ``cached_tokens``。provider 提供 ``cache_write_tokens`` 时它是独立字段，
    因此写入量永远不会从缓存读取量中扣除。
    """
    prompt_tokens = raw_usage.get("prompt_tokens") or 0
    details = raw_usage.get("prompt_tokens_details") or {}
    cached = details.get("cached_tokens")
    if cached is None:
        cached = raw_usage.get("prompt_cache_hit_tokens")
    if cached is None:
        cached = raw_usage.get("cached_tokens")
    cache_read_tokens = int(cached or 0)
    cache_write_tokens = int(details.get("cache_write_tokens") or 0)

    input_tokens = max(0, prompt_tokens - cache_read_tokens - cache_write_tokens)
    # OpenAI 的 completion_tokens 已包含 reasoning_tokens。
    output_tokens = int(raw_usage.get("completion_tokens") or 0)
    completion_details = raw_usage.get("completion_tokens_details") or {}
    usage: Usage = {
        "input": input_tokens,
        "output": output_tokens,
        "cacheRead": cache_read_tokens,
        "cacheWrite": cache_write_tokens,
        "reasoning": int(
            completion_details.get("reasoning_tokens")
            or raw_usage.get("reasoning_tokens")
            or 0
        ),
        "totalTokens": input_tokens
        + output_tokens
        + cache_read_tokens
        + cache_write_tokens,
        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0},
    }
    calculate_cost(cast("AnyModel", model), usage)
    if is_open_router_model(cast("dict[str, Any]", model)):
        apply_open_router_reported_cost(
            usage, cast(OpenRouterUsageAccounting, raw_usage)
        )
    return usage


def map_stop_reason(reason: str | None) -> dict[str, Any]:
    """把 OpenAI 的 ``finish_reason`` 映射为停止原因和可选错误消息."""
    if reason is None:
        return {"stopReason": "stop"}
    if reason in ("stop", "end"):
        return {"stopReason": "stop"}
    if reason == "length":
        return {"stopReason": "length"}
    if reason in ("function_call", "tool_calls"):
        return {"stopReason": "toolUse"}
    if reason == "content_filter":
        return {
            "stopReason": "error",
            "errorMessage": "Provider finish_reason: content_filter",
        }
    if reason == "network_error":
        return {
            "stopReason": "error",
            "errorMessage": "Provider finish_reason: network_error",
        }
    return {"stopReason": "error", "errorMessage": f"Provider finish_reason: {reason}"}


def format_stream_error(error: object) -> str:
    """格式化 OpenAI 兼容流式块中的错误载荷.

    网关可能用仅含错误的块结束流，而不是提供 ``finish_reason``
    （例如 magpie 发送 ``{"error": {"message": ..., "type": "api_error"}}``）。
    返回 provider 自己的消息，避免适配器用通用的 missing-finish-reason
    错误替换它。
    """
    if isinstance(error, str):
        return error.strip() or "Provider reported a stream error"
    if isinstance(error, dict):
        message = error.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()
    return safe_json_stringify(error)


# ---------------------------------------------------------------------------
# 请求构建（createClient 请求头、convertMessages、buildParams）
# ---------------------------------------------------------------------------


class OpenAICompletionsOptions(StreamOptions, total=False):
    """``StreamOptions`` 加上 OpenAI completions 的请求扩展字段."""

    toolChoice: str | dict[str, Any]
    reasoningEffort: Literal["minimal", "low", "medium", "high", "xhigh", "max"]
    thinkingBudgets: ThinkingBudgets


class ConvertCompletionsMessagesOptions(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    grammarToolInputProperties: dict[str, str]


class CacheControl(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    type: Literal["ephemeral"]
    ttl: NotRequired[str]


@dataclass
class HttpClientConfig:
    """``createClient()`` 交给传输层的配置（替代 OpenAI SDK 客户端）."""

    api_key: str
    base_url: str
    default_headers: dict[str, str]


def build_request_headers(
    model: Model[Literal["openai-completions"]],
    context: TranscriptContext,
    options_headers: ProviderHeaders | None = None,
    identity: ClientIdentity | None = None,
    session_id: str | None = None,
    compat: ResolvedOpenAICompletionsCompat | None = None,
) -> dict[str, str]:
    """身份、Copilot、会话亲和性、模型和请求头，按此顺序排列."""
    compatibility = compat if compat is not None else get_compat(model)
    headers: dict[str, str | None] = {
        **get_identity_headers(model, identity),
        **(model.get("headers") or {}),
    }
    if model["provider"] == "github-copilot":
        copilot_headers = build_copilot_dynamic_headers(
            {
                "messages": context["messages"],
                "hasImages": has_copilot_vision_input(context["messages"]),
            }
        )
        headers.update(copilot_headers)

    if session_id and compatibility["sendSessionAffinityHeaders"]:
        if compatibility["sessionAffinityFormat"] == "openrouter":
            headers["x-session-id"] = session_id
        else:
            if compatibility["sessionAffinityFormat"] == "openai":
                headers["session_id"] = session_id
            headers["x-client-request-id"] = session_id
            headers["x-session-affinity"] = session_id

    # 最后合并 options 的请求头，使它们可以覆盖默认值。
    if options_headers:
        headers.update(options_headers)

    return {key: value for key, value in headers.items() if value is not None}


def create_client(
    model: Model[Literal["openai-completions"]],
    context: TranscriptContext,
    api_key: str,
    options_headers: ProviderHeaders | None = None,
    identity: ClientIdentity | None = None,
    session_id: str | None = None,
    compat: ResolvedOpenAICompletionsCompat | None = None,
) -> HttpClientConfig:
    """按模型与凭据构造客户端配置；显式传入的头覆盖默认值."""
    return HttpClientConfig(
        api_key=api_key,
        base_url=model["baseUrl"],
        default_headers=build_request_headers(
            model, context, options_headers, identity, session_id, compat
        ),
    )


def resolve_thinking_token_budget_field(
    compat: ResolvedOpenAICompletionsCompat,
) -> str | None:
    """决定思考预算用哪个字段名；该模型没有此约定时返回 None."""
    if thinking_token_budget_field_value := compat.get("thinkingTokenBudgetField"):
        return thinking_token_budget_field_value
    if compat.get("supportsThinkingTokenBudget"):
        return "thinking_token_budget"
    return None


def resolve_clamped_thinking_budget(
    model: Model[Literal["openai-completions"]],
    options: OpenAICompletionsOptions | None,
    params: dict[str, Any],
) -> int | None:
    """取夹在合法区间内的思考预算；超限时按上限截断而不是直接报错."""
    reasoning_effort = (options or {}).get("reasoningEffort")
    if not reasoning_effort or not model.get("reasoning"):
        return None
    ceiling = (
        params.get("max_tokens")
        or params.get("max_completion_tokens")
        or model["maxTokens"]
    )
    budget = clamp_thinking_budget_to_answer_room(
        thinking_budget_for_level(
            reasoning_effort, (options or {}).get("thinkingBudgets")
        ),
        int(ceiling),
    )
    return budget if budget > 0 else None


def build_chat_template_values(
    model: Model[Literal["openai-completions"]],
    options: OpenAICompletionsOptions | None,
    values: dict[str, Any],
    thinking_budget: int | None = None,
) -> dict[str, Any] | None:
    """按选项拼装 chat template 变量；预算变化时写入对应键."""
    resolved_values: dict[str, Any] = {}
    for key, value in values.items():
        resolved = resolve_chat_template_kwarg_value(
            model, options, value, thinking_budget
        )
        if resolved is not None:
            resolved_values[key] = resolved
    return resolved_values or None


def resolve_chat_template_kwarg_value(
    model: Model[Literal["openai-completions"]],
    options: OpenAICompletionsOptions | None,
    value: Any,
    thinking_budget: int | None = None,
) -> Any:
    """解析单个 chat template 参数；未设置时用预算推导值."""
    if not isinstance(value, dict):
        return value

    reasoning_effort = (options or {}).get("reasoningEffort")
    if not reasoning_effort and value.get("omitWhenOff"):
        return None
    if value.get("$var") == "thinking.enabled":
        return bool(reasoning_effort)
    if value.get("$var") == "thinking.budget":
        return thinking_budget

    level_map = model.get("thinkingLevelMap") or {}
    mapped_value = (
        level_map.get(reasoning_effort) if reasoning_effort else level_map.get("off")
    )
    if mapped_value is None:
        return reasoning_effort
    return mapped_value if isinstance(mapped_value, str) else None


def get_compat_cache_control(
    compat: ResolvedOpenAICompletionsCompat, cache_retention: CacheRetention
) -> CacheControl | None:
    """构造缓存控制字段；该模型不支持或显式关闭时返回 None."""
    if compat.get("cacheControlFormat") != "anthropic" or cache_retention == "none":
        return None
    ttl = (
        "1h"
        if cache_retention == "long" and compat.get("supportsLongCacheRetention")
        else None
    )
    return {"type": "ephemeral", "ttl": ttl} if ttl else {"type": "ephemeral"}


def apply_anthropic_cache_control(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    cache_control: CacheControl,
) -> None:
    """把缓存控制挂到工具列表上，让上游按 Anthropic 的语义缓存."""
    add_cache_control_to_system_prompt(messages, cache_control)
    add_cache_control_to_last_tool(tools, cache_control)
    add_cache_control_to_last_conversation_message(messages, cache_control)


def add_cache_control_to_system_prompt(
    messages: list[dict[str, Any]], cache_control: CacheControl
) -> None:
    """在 system 消息上打缓存标记；没有 system 消息时什么都不做."""
    for message in messages:
        if message["role"] in ("system", "developer"):
            add_cache_control_to_instruction_message(message, cache_control)
            return


def add_cache_control_to_last_conversation_message(
    messages: list[dict[str, Any]], cache_control: CacheControl
) -> None:
    """在最后一条对话消息上打缓存标记，让续接请求命中前缀缓存."""
    for message in reversed(messages):
        if message["role"] in (
            "user",
            "assistant",
            "tool",
        ) and add_cache_control_to_message(message, cache_control):
            return


def add_cache_control_to_last_tool(
    tools: list[dict[str, Any]] | None, cache_control: CacheControl
) -> None:
    """在最后一个工具定义上打缓存标记；无工具时直接返回."""
    if not tools:
        return
    tools[-1]["cache_control"] = cache_control


def add_cache_control_to_instruction_message(
    message: dict[str, Any], cache_control: CacheControl
) -> bool:
    """在指令消息上打缓存标记并返回是否真的加上."""
    return add_cache_control_to_text_content(message, cache_control)


def add_cache_control_to_message(
    message: dict[str, Any], cache_control: CacheControl
) -> bool:
    """按角色决定是否给该消息打缓存标记."""
    if message["role"] in ("user", "assistant", "tool"):
        return add_cache_control_to_text_content(message, cache_control)
    return False


def add_cache_control_to_text_content(
    message: dict[str, Any], cache_control: CacheControl
) -> bool:
    """给消息的文本内容打缓存标记；内容形状不支持时返回 False 而不是强改."""
    content = message.get("content")
    if isinstance(content, str):
        if not content:
            return False
        message["content"] = [
            {"type": "text", "text": content, "cache_control": cache_control}
        ]
        return True

    if not isinstance(content, list):
        return False

    for part in reversed(content):
        if isinstance(part, dict) and part.get("type") == "text":
            part["cache_control"] = cache_control
            return True
    return False


def has_tool_history(messages: list[Any]) -> bool:
    """对话记录中是否包含工具调用或工具结果."""
    for msg in messages:
        if msg["role"] == "toolResult":
            return True
        if msg["role"] == "assistant" and any(
            block["type"] == "toolCall" for block in msg["content"]
        ):
            return True
    return False


def convert_messages(
    model: Model[Literal["openai-completions"]],
    context: TranscriptContext,
    compat: ResolvedOpenAICompletionsCompat,
    options: ConvertCompletionsMessagesOptions | None = None,
) -> list[dict[str, Any]]:
    """把对话记录转换为 OpenAI chat completion 消息."""
    options = options or {}
    normalized_context = resolve_transcript(
        context, compat.get("supportsMidConvoSystemMessages")
    )

    def normalize_tool_call_id(id: str) -> str:
        # 处理 OpenAI Responses API 的竖线分隔 ID：
        """把含分隔符的工具调用 ID 拆开并规整，避免超长或非法字符."""
        # `{call_id}|{id}`，其中 `{id}` 可能长达 400+ 字符且包含特殊字符。
        if "|" in id:
            separator_index = id.index("|")
            call_id = re.sub(r"[^a-zA-Z0-9_-]", "_", id[:separator_index])
            item_id = re.sub(r"[^a-zA-Z0-9_-]", "_", id[separator_index + 1 :])
            combined_id = f"{call_id}_{item_id}" if item_id else call_id
            if len(combined_id) <= 40:
                return combined_id
            hash_ = short_hash(id)[:8]
            prefix = call_id[: max(1, 40 - len(hash_) - 1)]
            return f"{prefix}_{hash_}"

        if model["provider"] == "openai":
            return id[:40] if len(id) > 40 else id
        return id

    transformed_messages: list[Any] = transform_messages(
        normalized_context["messages"],
        cast("Model[Any]", model),
        lambda id, _model, _msg: normalize_tool_call_id(id),
    )
    transcript_tools = resolve_transcript_tools(
        normalized_context["messages"],
        (
            "additions"
            if compat.get("supportsMidConvoSystemMessages") is True
            and compat.get("supportsMidConvoToolAdditions") is True
            else "none"
        ),
    )
    instruction_role = (
        "developer"
        if model.get("reasoning") and compat["supportsDeveloperRole"]
        else "system"
    )

    params: list[dict[str, Any]] = []
    last_role: str | None = None
    system_index = 0
    grammar_props = options.get("grammarToolInputProperties") or {}

    index = 0
    while index < len(transformed_messages):
        msg: Any = transformed_messages[index]

        # 有些 provider 不允许 user 消息紧跟在工具结果之后。
        if (
            compat["requiresAssistantAfterToolResult"]
            and last_role == "toolResult"
            and msg["role"] == "user"
        ):
            params.append(
                {"role": "assistant", "content": "I have processed the tool results."}
            )

        if msg["role"] == "system":
            # transformMessages 保持 system 消息的顺序，因此它们的位置
            # 与对话记录一致。
            folded = system_index >= transcript_tools["foldedSystemMessages"]
            system_index += 1
            added_tools = (msg.get("toolsAdded") or []) if folded else []
            if added_tools:
                params.append(
                    {"role": "system", "tools": convert_tools(added_tools, compat)}
                )
            text = (
                get_system_message_text(msg)
                if index == 0
                else render_system_message_update(msg)
            )
            if text:
                params.append(
                    {"role": instruction_role, "content": sanitize_surrogates(text)}
                )

        elif msg["role"] == "user":
            if isinstance(msg["content"], str):
                params.append(
                    {"role": "user", "content": sanitize_surrogates(msg["content"])}
                )
            else:
                content = [
                    {"type": "text", "text": sanitize_surrogates(item["text"])}
                    if item["type"] == "text"
                    else {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:{item['mimeType']};base64,{item['data']}"
                        },
                    }
                    for item in msg["content"]
                    if item["type"] != "text" or item["text"]
                ]
                if content:
                    params.append({"role": "user", "content": content})

        elif msg["role"] == "assistant":
            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": ""
                if compat["requiresAssistantAfterToolResult"]
                or compat["requiresNonNullAssistantContent"]
                else None,
            }

            text_parts = [
                {"type": "text", "text": sanitize_surrogates(block["text"])}
                for block in msg["content"]
                if block["type"] == "text" and block["text"].strip()
            ]
            assistant_text = "".join(part["text"] for part in text_parts)

            thinking_blocks = [
                block for block in msg["content"] if block["type"] == "thinking"
            ]
            tool_calls = [
                block for block in msg["content"] if block["type"] == "toolCall"
            ]
            signed_details = next(
                (
                    details
                    for details in (
                        parse_open_ai_reasoning_details(block.get("thinkingSignature"))
                        for block in thinking_blocks
                    )
                    if details is not None
                ),
                None,
            )
            legacy_details = [
                detail
                for detail in (
                    parse_legacy_encrypted_reasoning_detail(
                        tool_call.get("thoughtSignature")
                    )
                    for tool_call in tool_calls
                )
                if detail is not None
            ]
            preserved_details = signed_details or (legacy_details or None)

            non_empty_thinking = [
                block for block in thinking_blocks if block["thinking"].strip()
            ]
            if non_empty_thinking:
                if compat["requiresThinkingAsText"]:
                    # 把 thinking 块转换为纯文本（不加标签，避免模型模仿）。
                    thinking_text = "\n\n".join(
                        sanitize_surrogates(block["thinking"])
                        for block in non_empty_thinking
                    )
                    assistant_msg["content"] = [
                        {"type": "text", "text": thinking_text},
                        *text_parts,
                    ]
                else:
                    # 以普通字符串发送 assistant 内容：标准线格式。
                    if assistant_text:
                        assistant_msg["content"] = assistant_text

                    if not preserved_details:
                        signature = non_empty_thinking[0].get("thinkingSignature")
                        if (
                            model["provider"] == "opencode-go"
                            and signature == "reasoning"
                        ):
                            signature = "reasoning_content"
                        if signature and is_open_ai_completions_reasoning_field(
                            signature
                        ):
                            assistant_msg[signature] = "\n".join(
                                block["thinking"] for block in non_empty_thinking
                            )
            elif assistant_text:
                assistant_msg["content"] = assistant_text

            if tool_calls:
                wire_tool_calls: list[dict[str, Any]] = []
                for tool_call in tool_calls:
                    custom_input_property = grammar_props.get(tool_call["name"])
                    if custom_input_property is not None:
                        wire_tool_calls.append(
                            {
                                "id": tool_call["id"],
                                "type": "custom",
                                "custom": {
                                    "name": tool_call["name"],
                                    "input": sanitize_surrogates(
                                        get_grammar_tool_input(
                                            tool_call["name"],
                                            tool_call["arguments"],
                                            custom_input_property,
                                        )
                                    ),
                                },
                            }
                        )
                        continue
                    wire_tool_calls.append(
                        {
                            "id": tool_call["id"],
                            "type": "function",
                            "function": {
                                "name": tool_call["name"],
                                "arguments": json.dumps(
                                    tool_call["arguments"],
                                    separators=(",", ":"),
                                    ensure_ascii=False,
                                ),
                            },
                        }
                    )
                assistant_msg["tool_calls"] = wire_tool_calls

            if preserved_details:
                assistant_msg["reasoning_details"] = preserved_details
            if (
                compat["requiresReasoningContentOnAssistantMessages"]
                and model.get("reasoning")
                and assistant_msg.get("reasoning_content") is None
            ):
                assistant_msg["reasoning_content"] = ""

            # 跳过没有内容和工具调用的 assistant 消息：有些 provider
            # 要求 "要么有 content，要么有 tool_calls，不能都没有"。
            assistant_content = assistant_msg.get("content")
            has_content = (
                bool(assistant_content) if assistant_content is not None else False
            )
            if not has_content and not assistant_msg.get("tool_calls"):
                index += 1
                continue
            params.append(assistant_msg)

        elif msg["role"] == "toolResult":
            image_blocks: list[dict[str, Any]] = []
            next_index = index
            while (
                next_index < len(transformed_messages)
                and transformed_messages[next_index]["role"] == "toolResult"
            ):
                tool_msg: Any = transformed_messages[next_index]
                text_result = "\n".join(
                    block["text"]
                    for block in tool_msg["content"]
                    if block["type"] == "text"
                )
                has_images = any(
                    block["type"] == "image" for block in tool_msg["content"]
                )
                has_text = bool(text_result.strip())
                tool_result_text = (
                    text_result
                    if has_text
                    else "(see attached image)"
                    if has_images
                    else "(no tool output)"
                )
                tool_result_msg: dict[str, Any] = {
                    "role": "tool",
                    "content": sanitize_surrogates(tool_result_text),
                    "tool_call_id": tool_msg["toolCallId"],
                }
                if compat["requiresToolResultName"] and tool_msg.get("toolName"):
                    tool_result_msg["name"] = tool_msg["toolName"]
                params.append(tool_result_msg)

                if has_images and "image" in model["input"]:
                    image_blocks.extend(
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:{block['mimeType']};base64,{block['data']}"
                            },
                        }
                        for block in tool_msg["content"]
                        if block["type"] == "image"
                    )
                next_index += 1

            index = next_index - 1

            if image_blocks:
                if compat["requiresAssistantAfterToolResult"]:
                    params.append(
                        {
                            "role": "assistant",
                            "content": "I have processed the tool results.",
                        }
                    )
                params.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": "Attached image(s) from tool result:",
                            },
                            *image_blocks,
                        ],
                    }
                )
                last_role = "user"
            else:
                last_role = "toolResult"

            index += 1
            continue

        last_role = msg["role"]
        index += 1

    return params


# ---------------------------------------------------------------------------
# thinkingFormat 各格式的思考参数
# ---------------------------------------------------------------------------
# 10 个格式原本挤在 build_params 里（50 分支 / 118 语句），拆成每格式一个
# 函数。``ThinkingFormat`` 是互斥的 Literal 联合，边界天然存在。
# 前置条件 ``model.get("reasoning")`` 由 ``apply_thinking_params`` 统一检查，
# 各函数不再重复；模型不支持推理时这 10 个分支本来也一条都不会命中。
#
# 所有格式函数用统一的 ``_ThinkCtx`` 入参，这样分派是纯表驱动查找，
# 不必再按签名二次分类。


@dataclass
class _ThinkCtx:
    """一次思考参数写入所需的全部输入."""

    params: dict[str, Any]
    model: Model[Literal["openai-completions"]]
    options: OpenAICompletionsOptions | None
    compatibility: ResolvedOpenAICompletionsCompat
    thinking_budget: int | None
    # 来源是 OpenAICompletionsOptions 的 reasoningEffort，已有精确类型；
    # level_map 保持 Any 是因为 thinkingLevelMap 的 schema 本身宽松。
    reasoning_effort: ThinkingLevel | None
    level_map: dict[str, Any]


def _apply_zai_thinking(ctx: _ThinkCtx) -> None:
    ctx.params["thinking"] = (
        {"type": "enabled", "clear_thinking": False}
        if ctx.reasoning_effort
        else {"type": "disabled"}
    )
    if ctx.reasoning_effort and ctx.compatibility["supportsReasoningEffort"]:
        mapped = ctx.level_map.get(ctx.reasoning_effort)
        effort = ctx.reasoning_effort if mapped is None else mapped
        if isinstance(effort, str):
            ctx.params["reasoning_effort"] = effort


def _apply_qwen_thinking(ctx: _ThinkCtx) -> None:
    ctx.params["enable_thinking"] = bool(ctx.reasoning_effort)
    if ctx.reasoning_effort and ctx.compatibility["supportsReasoningEffort"]:
        effort = ctx.level_map.get(ctx.reasoning_effort) or ctx.reasoning_effort
        if isinstance(effort, str):
            ctx.params["reasoning_effort"] = effort


def _apply_qwen_chat_template_thinking(ctx: _ThinkCtx) -> None:
    ctx.params["chat_template_kwargs"] = {
        "enable_thinking": bool(ctx.reasoning_effort),
        "preserve_thinking": True,
    }


def _apply_chat_template_thinking(ctx: _ThinkCtx) -> None:
    chat_template_kwargs = build_chat_template_values(
        ctx.model,
        ctx.options,
        ctx.compatibility["chatTemplateKwargs"],
        ctx.thinking_budget,
    )
    if chat_template_kwargs:
        ctx.params["chat_template_kwargs"] = chat_template_kwargs


def _apply_baseten_thinking(ctx: _ThinkCtx) -> None:
    chat_template_args = build_chat_template_values(
        ctx.model,
        ctx.options,
        ctx.compatibility["chatTemplateArgs"],
        ctx.thinking_budget,
    )
    if chat_template_args:
        ctx.params["chat_template_args"] = chat_template_args
    if ctx.compatibility["supportsReasoningEffort"]:
        mapped = (
            ctx.level_map.get(ctx.reasoning_effort)
            if ctx.reasoning_effort
            else ctx.level_map.get("off")
        )
        effort = ctx.reasoning_effort if mapped is None else mapped
        if isinstance(effort, str):
            ctx.params["reasoning_effort"] = effort


def _apply_deepseek_thinking(ctx: _ThinkCtx) -> None:
    if ctx.reasoning_effort:
        ctx.params["thinking"] = {"type": "enabled"}
    elif ctx.level_map.get("off") is not None or "off" not in ctx.level_map:
        ctx.params["thinking"] = {"type": "disabled"}
    if ctx.reasoning_effort and ctx.compatibility["supportsReasoningEffort"]:
        ctx.params["reasoning_effort"] = (
            ctx.level_map.get(ctx.reasoning_effort) or ctx.reasoning_effort
        )


def _apply_openrouter_thinking(ctx: _ThinkCtx) -> None:
    if ctx.reasoning_effort:
        ctx.params["reasoning"] = {
            "effort": ctx.level_map.get(ctx.reasoning_effort) or ctx.reasoning_effort
        }
    elif ctx.level_map.get("off") is not None or "off" not in ctx.level_map:
        ctx.params["reasoning"] = {"effort": ctx.level_map.get("off") or "none"}


def _apply_ant_ling_thinking(ctx: _ThinkCtx) -> None:
    effort = ctx.level_map.get(ctx.reasoning_effort)
    if isinstance(effort, str):
        ctx.params["reasoning"] = {"effort": effort}


def _apply_together_thinking(ctx: _ThinkCtx) -> None:
    ctx.params["reasoning"] = {"enabled": bool(ctx.reasoning_effort)}
    if ctx.reasoning_effort and ctx.compatibility["supportsReasoningEffort"]:
        ctx.params["reasoning_effort"] = (
            ctx.level_map.get(ctx.reasoning_effort) or ctx.reasoning_effort
        )


def _apply_string_thinking(ctx: _ThinkCtx) -> None:
    if ctx.reasoning_effort:
        ctx.params["thinking"] = (
            ctx.level_map.get(ctx.reasoning_effort) or ctx.reasoning_effort
        )
    elif ctx.level_map.get("off") is not None or "off" not in ctx.level_map:
        ctx.params["thinking"] = ctx.level_map.get("off") or "none"


def _apply_default_reasoning_effort(ctx: _ThinkCtx) -> None:
    """没有专属 thinkingFormat 时的通用 ``reasoning_effort`` 写入."""
    if ctx.reasoning_effort and ctx.compatibility["supportsReasoningEffort"]:
        ctx.params["reasoning_effort"] = (
            ctx.level_map.get(ctx.reasoning_effort) or ctx.reasoning_effort
        )
    elif not ctx.reasoning_effort and ctx.compatibility["supportsReasoningEffort"]:
        off_value = ctx.level_map.get("off")
        if isinstance(off_value, str):
            ctx.params["reasoning_effort"] = off_value


_THINKING_HANDLERS: dict[str, Callable[[_ThinkCtx], None]] = {
    "zai": _apply_zai_thinking,
    "qwen": _apply_qwen_thinking,
    "qwen-chat-template": _apply_qwen_chat_template_thinking,
    "chat-template": _apply_chat_template_thinking,
    "baseten": _apply_baseten_thinking,
    "deepseek": _apply_deepseek_thinking,
    "openrouter": _apply_openrouter_thinking,
    "ant-ling": _apply_ant_ling_thinking,
    "together": _apply_together_thinking,
    "string-thinking": _apply_string_thinking,
}


def apply_thinking_params(
    params: dict[str, Any],
    model: Model[Literal["openai-completions"]],
    options: OpenAICompletionsOptions | None,
    compatibility: ResolvedOpenAICompletionsCompat,
    thinking_budget: int | None,
) -> None:
    """按 ``thinkingFormat`` 分派到对应格式的写入函数.

    所有分支原本都带 ``model.get("reasoning")`` 前置条件，这里统一检查一次，
    因此不支持推理的模型直接跳过，与拆分前等价。
    """
    if not model.get("reasoning"):
        return

    reasoning_effort = (options or {}).get("reasoningEffort")
    # 基线 10 个分支都写 ``and reasoning_effort``，ant-ling 不满足时落到最后的
    # ``elif not reasoning_effort and ...`` 兜底，写 ``level_map["off"]``。
    # 但 ant-ling 的 off 语义与兜底不同：真实 catalog 里 ant-ling 只有
    # Ring-2.6-1T 是 reasoning 模型，其 off 映射为 None，而兜底要求
    # ``isinstance(off_value, str)`` 才写入，所以基线在该模型上也什么都不写。
    # 保留这条 guard 是为了把「ant-ling 没指定 effort 时什么都不做」显式化，
    # 而不是让它绕道兜底分支。
    if reasoning_effort is None and compatibility["thinkingFormat"] == "ant-ling":
        return

    ctx = _ThinkCtx(
        params=params,
        model=model,
        options=options,
        compatibility=compatibility,
        thinking_budget=thinking_budget,
        reasoning_effort=reasoning_effort,
        level_map=cast("dict[str, Any]", model.get("thinkingLevelMap") or {}),
    )
    handler = _THINKING_HANDLERS.get(compatibility["thinkingFormat"])
    if handler is None:
        _apply_default_reasoning_effort(ctx)
    else:
        handler(ctx)


def _apply_output_limits(
    params: dict[str, Any],
    options: OpenAICompletionsOptions,
    compatibility: ResolvedOpenAICompletionsCompat,
) -> None:
    """写入输出上限与采样温度；两者都来自请求选项."""
    if max_tokens_value := options.get("maxTokens"):
        if compatibility["maxTokensField"] == "max_tokens":
            # 已被 OpenAI 弃用，但有些 OpenAI 兼容 provider 只接受它。
            params["max_tokens"] = max_tokens_value
        else:
            params["max_completion_tokens"] = max_tokens_value

    if (temperature_value := options.get("temperature")) is not None:
        params["temperature"] = temperature_value


def _apply_request_tools(
    params: dict[str, Any],
    transcript_tools: TranscriptTools,
    context: TranscriptContext,
    compatibility: ResolvedOpenAICompletionsCompat,
) -> None:
    """写入工具声明；带工具历史但本次无工具时按兼容项显式清空."""
    if transcript_tools["requestTools"]:
        params["tools"] = convert_tools(transcript_tools["requestTools"], compatibility)
        if compatibility["zaiToolStream"]:
            params["tool_stream"] = True
    elif compatibility["requiresToolsWithToolHistory"] and has_tool_history(
        context["messages"]
    ):
        params["tools"] = []


def _apply_routing(
    params: dict[str, Any], model: Model[Literal["openai-completions"]]
) -> None:
    """写入 OpenRouter / Vercel 网关的路由偏好，两者都来自模型 compat."""
    explicit_compat = model.get("compat") or {}
    if open_router_routing_value := explicit_compat.get("openRouterRouting"):
        params["provider"] = open_router_routing_value

    routing = explicit_compat.get("vercelGatewayRouting")
    if routing and (routing.get("only") or routing.get("order")):
        gateway_options: dict[str, Any] = {}
        if only_value := routing.get("only"):
            gateway_options["only"] = only_value
        if order_value := routing.get("order"):
            gateway_options["order"] = order_value
        params["providerOptions"] = {"gateway": gateway_options}


def build_params(
    model: Model[Literal["openai-completions"]],
    context: TranscriptContext,
    options: OpenAICompletionsOptions | None = None,
    compat: ResolvedOpenAICompletionsCompat | None = None,
    cache_retention: CacheRetention | None = None,
    grammar_tool_input_properties: dict[str, str] | None = None,
) -> dict[str, Any]:
    """为一次流式调用构建 chat completions 请求体."""
    options = options or {}
    compatibility = compat if compat is not None else get_compat(model)
    retention = (
        cache_retention
        if cache_retention is not None
        else resolve_cache_retention(options.get("cacheRetention"), options.get("env"))
    )
    grammar_props = (
        grammar_tool_input_properties
        if grammar_tool_input_properties is not None
        else create_grammar_tool_input_properties(
            get_declared_tools(context["messages"]),
            compatibility["supportsOpenAIGrammarTools"],
        )
    )

    transcript_tools = resolve_transcript_tools(
        context["messages"],
        (
            "additions"
            if compatibility.get("supportsMidConvoSystemMessages") is True
            and compatibility.get("supportsMidConvoToolAdditions") is True
            else "none"
        ),
    )
    messages = convert_messages(
        model, context, compatibility, {"grammarToolInputProperties": grammar_props}
    )
    cache_control = get_compat_cache_control(compatibility, retention)
    prompt_cache_key_mode = compatibility.get("promptCacheKeyMode") or "auto"
    supports_prompt_cache_key = prompt_cache_key_mode == "enabled" or (
        prompt_cache_key_mode == "auto"
        and (
            "api.openai.com" in model["baseUrl"]
            or (retention == "long" and compatibility["supportsLongCacheRetention"])
        )
    )

    params: dict[str, Any] = {
        "model": model["id"],
        "messages": messages,
        "stream": True,
    }
    if retention != "none" and supports_prompt_cache_key:
        params["prompt_cache_key"] = clamp_open_ai_prompt_cache_key(
            options.get("sessionId")
        )
    if retention == "long" and compatibility["supportsLongCacheRetention"]:
        params["prompt_cache_retention"] = "24h"

    if compatibility["supportsUsageInStreaming"] is not False:
        params["stream_options"] = {"include_usage": True}

    if compatibility["supportsStore"]:
        params["store"] = False

    _apply_output_limits(params, options, compatibility)

    _apply_request_tools(params, transcript_tools, context, compatibility)

    if cache_control is not None:
        apply_anthropic_cache_control(messages, params.get("tools"), cache_control)

    if tool_choice_value := options.get("toolChoice"):
        params["tool_choice"] = tool_choice_value

    if (vllm_priority_value := compatibility.get("vllmPriority")) is not None:
        params["priority"] = vllm_priority_value

    thinking_token_budget_field = resolve_thinking_token_budget_field(compatibility)
    thinking_budget = resolve_clamped_thinking_budget(model, options, params)
    reasoning_effort = options.get("reasoningEffort")

    apply_thinking_params(params, model, options, compatibility, thinking_budget)

    # 用顶层 budget 字段限制 reasoning。与 thinkingFormat 无关：
    # 同一服务器可以服务 zai、qwen 或 chat-template 模型。
    if thinking_token_budget_field and thinking_budget is not None:
        params[thinking_token_budget_field] = thinking_budget

    _apply_routing(params, model)

    # 放在最后，使模型和请求采样参数覆盖命名的请求字段。
    sampling_params = resolve_sampling_params(
        model, reasoning_effort or "off", options.get("samplingParams")
    )
    if sampling_params:
        params.update(sampling_params)

    return params


# ---------------------------------------------------------------------------
# 流式传输
# ---------------------------------------------------------------------------


def stream(
    model: Model[Literal["openai-completions"]],
    context: TranscriptContext,
    options: OpenAICompletionsOptions | None = None,
) -> AssistantMessageEventStream:
    """流式传输 chat completion，并把块归一化为 seed 事件."""
    options = options or {}
    output = create_assistant_output(model, "openai-completions")
    event_stream = AssistantMessageEventStream()

    async def run() -> None:
        # `reasoning_details` 是重放元数据，不是用户可见的流式增量。
        """驱动一次 chat completions 流式调用，逐块推送并转成错误终态."""
        # 流式期间保留在内存中，等块结束后再序列化一次。
        # （块结束后统一序列化。）
        streamed_reasoning_details: list[dict[str, Any]] | None = None

        def apply_streamed_reasoning_details(block: dict[str, Any]) -> None:
            """把流式累积的 reasoning 细节一次性写进签名块."""
            if streamed_reasoning_details is not None:
                block["thinkingSignature"] = json.dumps(
                    streamed_reasoning_details,
                    separators=(",", ":"),
                    ensure_ascii=False,
                )

        try:
            api_key = get_client_api_key(
                model["provider"], options.get("apiKey"), options.get("headers")
            )
            compat = get_compat(model)
            grammar_tool_input_properties = create_grammar_tool_input_properties(
                get_declared_tools(context["messages"]),
                compat["supportsOpenAIGrammarTools"],
            )
            cache_retention = resolve_cache_retention(
                options.get("cacheRetention"), options.get("env")
            )
            cache_session_id = (
                options.get("sessionId") if cache_retention != "none" else None
            )
            client = create_client(
                model,
                context,
                api_key,
                options.get("headers"),
                options.get("identity"),
                cache_session_id,
                compat,
            )
            params = build_params(
                model,
                context,
                options,
                compat,
                cache_retention,
                grammar_tool_input_properties,
            )
            on_payload = options.get("onPayload")
            if on_payload is not None:
                next_params = await _maybe_await(
                    on_payload(params, cast("Model[Any]", model))
                )
                if next_params is not None:
                    params = next_params

            retry_options = build_retry_options(options)

            url = client.base_url.rstrip("/") + "/chat/completions"
            headers = {
                **client.default_headers,
                "Authorization": f"Bearer {client.api_key}",
            }
            headers.setdefault("Content-Type", "application/json")

            on_response = options.get("onResponse")

            def opened(status: int, response_headers: dict[str, str]) -> None:
                """响应头到达时上报状态与头，供诊断."""
                if on_response is not None:
                    on_response(
                        {"status": status, "headers": response_headers},
                        cast("Model[Any]", model),
                    )

            opened_stream = await open_sse_stream(
                url,
                headers=headers,
                json_body=params,
                signal=options.get("signal"),
                timeout_ms=options.get("timeoutMs"),
                on_response=opened,
                retry_options=retry_options,
            )
            event_stream.push({"type": "start", "partial": output})

            blocks: list[dict[str, Any]] = cast(
                "list[dict[str, Any]]", output["content"]
            )
            text_block: dict[str, Any] | None = None
            thinking_block: dict[str, Any] | None = None
            has_finish_reason = False
            tool_call_blocks_by_index: dict[Any, dict[str, Any]] = {}
            tool_call_blocks_by_id: dict[str, dict[str, Any]] = {}
            tool_call_states: dict[int, dict[str, Any]] = {}

            def get_content_index(block: dict[str, Any]) -> int:
                """取该块在内容数组里的下标；不在数组里时返回 -1."""
                for item_index, candidate in enumerate(blocks):
                    if candidate is block:
                        return item_index
                return -1

            def custom_input(property_: str) -> dict[str, Any]:
                """构造一个自定义工具输入缓冲，供语法约束的工具参数流式拼接."""
                return {
                    "kind": "custom",
                    "property": property_,
                    "buffer": GrammarToolInputJsonBuffer(),
                }

            def finish_block(block: dict[str, Any]) -> None:
                """收束缓冲中的块并推送结束事件；下标无效时直接返回."""
                content_index = get_content_index(block)
                if content_index == -1:
                    return
                if block["type"] == "text":
                    event_stream.push(
                        {
                            "type": "text_end",
                            "contentIndex": content_index,
                            "content": block["text"],
                            "partial": output,
                        }
                    )
                elif block["type"] == "thinking":
                    apply_streamed_reasoning_details(block)
                    event_stream.push(
                        {
                            "type": "thinking_end",
                            "contentIndex": content_index,
                            "content": block["thinking"],
                            "partial": output,
                        }
                    )
                elif block["type"] == "toolCall":
                    state = tool_call_states.pop(id(block), None)
                    if state is None:
                        return
                    if state["input"]["kind"] == "custom":
                        delta = close_grammar_tool_input_json(
                            state["input"]["buffer"], state["input"]["property"], None
                        )
                        if delta is not None:
                            event_stream.push(
                                cast(
                                    "AssistantMessageEvent",
                                    {
                                        "type": "toolcall_delta",
                                        "contentIndex": content_index,
                                        "delta": delta,
                                        "partial": output,
                                    },
                                )
                            )
                    else:
                        block.update(state["input"]["arguments"].finish())
                    event_stream.push(
                        cast(
                            "AssistantMessageEvent",
                            {
                                "type": "toolcall_end",
                                "contentIndex": content_index,
                                "toolCall": cast("ToolCall", block),
                                "partial": output,
                            },
                        )
                    )

            def ensure_text_block() -> dict[str, Any]:
                """确保当前有文本块可写；没有就新建一个."""
                nonlocal text_block
                if text_block is None:
                    text_block = {"type": "text", "text": ""}
                    blocks.append(text_block)
                    event_stream.push(
                        {
                            "type": "text_start",
                            "contentIndex": get_content_index(text_block),
                            "partial": output,
                        }
                    )
                return text_block

            def ensure_thinking_block(thinking_signature: str) -> dict[str, Any]:
                """确保当前有对应签名的 thinking 块；没有就新建."""
                nonlocal thinking_block
                if thinking_block is None:
                    thinking_block = {
                        "type": "thinking",
                        "thinking": "",
                        "thinkingSignature": thinking_signature,
                    }
                    blocks.append(thinking_block)
                    event_stream.push(
                        {
                            "type": "thinking_start",
                            "contentIndex": get_content_index(thinking_block),
                            "partial": output,
                        }
                    )
                return thinking_block

            def ensure_tool_call_block(
                tool_call: dict[str, Any],
            ) -> tuple[dict[str, Any], dict[str, Any]]:
                """确保工具调用块存在并返回它与对应的流下标."""
                stream_index = (
                    tool_call.get("index")
                    if isinstance(tool_call.get("index"), int)
                    else None
                )
                function = tool_call.get("function") or {}
                custom = tool_call.get("custom") or {}
                name = function.get("name") or custom.get("name") or ""
                block = (
                    tool_call_blocks_by_index.get(stream_index)
                    if stream_index is not None
                    else None
                )
                if block is None and tool_call.get("id"):
                    block = tool_call_blocks_by_id.get(tool_call["id"])
                if block is None:
                    custom_input_property = (
                        grammar_tool_input_properties.get(name) or "input"
                        if tool_call.get("custom") and not tool_call.get("function")
                        else None
                    )
                    block = {
                        "type": "toolCall",
                        "id": tool_call.get("id") or "",
                        "name": name,
                        "arguments": {custom_input_property: ""}
                        if custom_input_property is not None
                        else {},
                    }
                    tool_call_states[id(block)] = {
                        "streamIndex": stream_index,
                        "input": (
                            custom_input(custom_input_property)
                            if custom_input_property is not None
                            else {
                                "kind": "json",
                                "arguments": ToolCallArgumentsStream(),
                            }
                        ),
                    }
                    if stream_index is not None:
                        tool_call_blocks_by_index[stream_index] = block
                    if id_value := tool_call.get("id"):
                        tool_call_blocks_by_id[id_value] = block
                    blocks.append(block)
                    event_stream.push(
                        cast(
                            "AssistantMessageEvent",
                            {
                                "type": "toolcall_start",
                                "contentIndex": get_content_index(block),
                                "partial": output,
                            },
                        )
                    )
                state = tool_call_states[id(block)]
                if stream_index is not None and state["streamIndex"] is None:
                    state["streamIndex"] = stream_index
                    tool_call_blocks_by_index[stream_index] = block
                if id_value := tool_call.get("id"):
                    tool_call_blocks_by_id[id_value] = block
                if not block["name"] and name:
                    block["name"] = name
                if (
                    tool_call.get("custom")
                    and not tool_call.get("function")
                    and state["input"]["kind"] != "custom"
                ):
                    custom_input_property = (
                        grammar_tool_input_properties.get(block["name"]) or "input"
                    )
                    block["arguments"] = {custom_input_property: ""}
                    state["input"] = custom_input(custom_input_property)
                return block, state

            async for chunk in parse_sse_json(opened_stream):
                on_provider_stream_event = options.get("onProviderStreamEvent")
                if on_provider_stream_event is not None:
                    await _maybe_await(
                        on_provider_stream_event(chunk, cast("Model[Any]", model))
                    )

                # OpenAI 兼容网关可能用一个仅含错误的块结束流
                # （没有 choices，也没有 finish_reason）。在这里抛出它，
                # 让 provider 自己的消息到达用户，而不是被下面
                # 的缺失 finish_reason 检查替换掉。
                stream_error = chunk.get("error")
                if stream_error is None and chunk.get("type") == "error":
                    stream_error = chunk
                if stream_error is not None:
                    raise RuntimeError(format_stream_error(stream_error))

                # OpenAI 将 ChatCompletionChunk.id 记录为唯一完成标识，
                # 流式完成的每个块都会携带它。
                if not output.get("responseId") and chunk.get("id"):
                    output["responseId"] = chunk["id"]
                chunk_model = chunk.get("model")
                if (
                    isinstance(chunk_model, str)
                    and chunk_model
                    and chunk_model != model["id"]
                    and not output.get("responseModel")
                ):
                    output["responseModel"] = chunk_model
                if isinstance(chunk.get("usage"), dict):
                    output["usage"] = parse_chunk_usage(chunk["usage"], model)

                choices = chunk.get("choices")
                choice = choices[0] if isinstance(choices, list) and choices else None
                if not isinstance(choice, dict):
                    continue

                # 回退：有些 provider（如 Moonshot）把 usage 放在
                # choice.usage 而不是标准的 chunk.usage 中。
                if not chunk.get("usage") and isinstance(choice.get("usage"), dict):
                    output["usage"] = parse_chunk_usage(choice["usage"], model)

                if finish_reason_value := choice.get("finish_reason"):
                    output["rawStopReason"] = finish_reason_value
                    finish_reason_result = map_stop_reason(choice["finish_reason"])
                    output["stopReason"] = finish_reason_result["stopReason"]
                    if error_message_value := finish_reason_result.get("errorMessage"):
                        output["errorMessage"] = error_message_value
                    has_finish_reason = True

                delta = choice.get("delta")
                if not isinstance(delta, dict):
                    continue

                # 先处理 reasoning 再处理 content：有些代理会把 reasoning
                # 和回答聚合成一个 delta，而 thinking 块必须排在前面。
                found_reasoning_field: str | None = None
                for field in ("reasoning_content", "reasoning", "reasoning_text"):
                    value = delta.get(field)
                    if isinstance(value, str) and value:
                        found_reasoning_field = field
                        break

                if found_reasoning_field is not None:
                    reasoning_delta = delta[found_reasoning_field]
                    if isinstance(reasoning_delta, str) and reasoning_delta:
                        thinking_signature = (
                            "reasoning_content"
                            if model["provider"] == "opencode-go"
                            and found_reasoning_field == "reasoning"
                            else found_reasoning_field
                        )
                        block = ensure_thinking_block(thinking_signature)
                        block["thinking"] += reasoning_delta
                        event_stream.push(
                            {
                                "type": "thinking_delta",
                                "contentIndex": get_content_index(block),
                                "delta": reasoning_delta,
                                "partial": output,
                            }
                        )

                reasoning_details = delta.get("reasoning_details")
                if isinstance(reasoning_details, list):
                    for detail in reasoning_details:
                        if not is_open_ai_reasoning_detail(detail):
                            continue
                        ensure_thinking_block("")
                        if streamed_reasoning_details is None:
                            streamed_reasoning_details = []
                        # 把 provider 的重放数据保存在签名字段中。OpenRouter
                        # 以增量形式流式发送 reasoning_details：连续的 text/summary
                        # 增量会合并，加密条目保持独立。
                        append_open_ai_reasoning_detail(
                            streamed_reasoning_details, detail
                        )

                content_delta = delta.get("content")
                if isinstance(content_delta, str) and content_delta:
                    block = ensure_text_block()
                    block["text"] += content_delta
                    event_stream.push(
                        {
                            "type": "text_delta",
                            "contentIndex": get_content_index(block),
                            "delta": content_delta,
                            "partial": output,
                        }
                    )

                tool_call_deltas = delta.get("tool_calls")
                if isinstance(tool_call_deltas, list):
                    for tool_call in tool_call_deltas:
                        if not isinstance(tool_call, dict):
                            continue
                        block, state = ensure_tool_call_block(tool_call)
                        if not block["id"] and tool_call.get("id"):
                            block["id"] = tool_call["id"]
                            tool_call_blocks_by_id[tool_call["id"]] = block
                        function = tool_call.get("function") or {}
                        custom = tool_call.get("custom") or {}
                        name = function.get("name") or custom.get("name")
                        if not block["name"] and name:
                            block["name"] = name

                        delta_text = ""
                        input_ = state["input"]
                        if function.get("arguments") and input_["kind"] == "json":
                            delta_text = function["arguments"]
                            block["arguments"] = input_["arguments"].append(delta_text)
                        elif custom.get("input") and input_["kind"] == "custom":
                            delta_text = (
                                append_grammar_tool_input_json_delta(
                                    input_["buffer"],
                                    input_["property"],
                                    custom["input"],
                                )
                                or ""
                            )
                            block["arguments"] = {
                                input_["property"]: input_["buffer"].input
                            }
                        event_stream.push(
                            cast(
                                "AssistantMessageEvent",
                                {
                                    "type": "toolcall_delta",
                                    "contentIndex": get_content_index(block),
                                    "delta": delta_text,
                                    "partial": output,
                                },
                            )
                        )

            for block in blocks:
                finish_block(block)

            signal = options.get("signal")
            if signal is not None and signal.aborted:
                raise RuntimeError("Request was aborted")
            if output["stopReason"] == "aborted":
                raise RuntimeError("Request was aborted")
            if not has_finish_reason and not compat["supportsFinishReason"]:
                output["stopReason"] = (
                    "toolUse"
                    if any(block["type"] == "toolCall" for block in output["content"])
                    else "stop"
                )
            if output["stopReason"] == "error":
                raise RuntimeError(
                    output.get("errorMessage")
                    or "Provider returned an error stop reason"
                )
            if (compat["supportsFinishReason"] and not has_finish_reason) or output[
                "stopReason"
            ] == "pending":
                raise RuntimeError("Stream ended without finish_reason")

            event_stream.push(
                {
                    "type": "done",
                    "reason": cast("Any", output["stopReason"]),
                    "message": output,
                }
            )
            event_stream.end()
        except Exception as error:  # noqa: BLE001 - 像 TS 版本一样编码在流中
            for error_block in output["content"]:
                if error_block["type"] == "thinking":
                    apply_streamed_reasoning_details(
                        cast("dict[str, Any]", error_block)
                    )
            signal = options.get("signal")
            output["stopReason"] = (
                "aborted" if signal is not None and signal.aborted else "error"
            )
            output["errorMessage"] = format_provider_error(
                normalize_provider_error(error)
            )
            # 通过 OpenRouter 访问的某些 provider 会在此字段提供额外信息。
            raw_metadata = getattr(getattr(error, "error", None), "metadata", None)
            raw_value = (
                getattr(raw_metadata, "raw", None) if raw_metadata is not None else None
            )
            if raw_value and str(raw_value) not in output["errorMessage"]:
                output["errorMessage"] = f"{output['errorMessage']}\n{raw_value}"
            event_stream.push(
                {
                    "type": "error",
                    "reason": "aborted"
                    if output["stopReason"] == "aborted"
                    else "error",
                    "error": output,
                }
            )
            event_stream.end()

    asyncio.get_running_loop().create_task(run())
    return event_stream


def stream_simple(
    model: Model[Literal["openai-completions"]],
    context: TranscriptContext,
    options: SimpleStreamOptions | None = None,
) -> AssistantMessageEventStream:
    """使用由 seed thinking 级别推导出的 reasoning effort 进行流式传输."""
    options = options or {}
    get_client_api_key(model["provider"], options.get("apiKey"), options.get("headers"))

    base: OpenAICompletionsOptions = cast(
        "OpenAICompletionsOptions",
        {
            **build_base_options(model, context, options, options.get("apiKey")),
            "toolChoice": options.get("toolChoice"),
        },
    )
    reasoning_value = options.get("reasoning")
    clamped_reasoning = (
        clamp_thinking_level(model, reasoning_value) if reasoning_value else None
    )
    reasoning_effort: Any = None if clamped_reasoning == "off" else clamped_reasoning
    base["reasoningEffort"] = reasoning_effort
    if (thinking_budgets_value := options.get("thinkingBudgets")) is not None:
        base["thinkingBudgets"] = thinking_budgets_value
    return stream(model, context, base)

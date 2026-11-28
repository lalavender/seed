"""OpenAI Chat Completions adapter: tool conversion, usage parsing, stop-reason
mapping, ``convertMessages()``, ``buildParams()``, and the streaming loop.
"""

import asyncio
import json
import re
import time
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Any, Literal, NotRequired, TypedDict, cast

from ..model.models_cost import calculate_cost
from ..model.models_thinking import clamp_thinking_level
from ..providers.model_schema import CacheRetention
from ..types import (
    AnyModel,
    AssistantMessage,
    AssistantMessageEvent,
    Model,
    ProviderHeaders,
    SimpleStreamOptions,
    StreamOptions,
    ThinkingBudgets,
    Tool,
    ToolCall,
    TranscriptContext,
    Usage,
)
from ..utils.error_body import (
    format_provider_error,
    normalize_provider_error,
    safe_json_stringify,
)
from ..utils.event_stream import AssistantMessageEventStream
from ..utils.hash import short_hash
from ..utils.identity import ClientIdentity, get_identity_headers
from ..utils.openrouter_cost import (
    apply_open_router_reported_cost,
    is_open_router_model,
)
from ..utils.provider_retry import ProviderRetryOptions
from ..utils.sanitize_unicode import sanitize_surrogates
from ..utils.streaming_json import ToolCallArgumentsStream
from ..utils.text import get_system_message_text, render_system_message_update
from ..utils.transcript import (
    get_declared_tools,
    resolve_transcript,
    resolve_transcript_tools,
)
from .core.constrained_sampling import (
    GrammarToolInputJsonBuffer,
    append_grammar_tool_input_json_delta,
    close_grammar_tool_input_json,
    create_grammar_tool_input_properties,
    get_grammar_tool_input,
    get_json_schema_tool_parameters,
    resolve_grammar_constrained_sampling,
    resolve_json_schema_strict_sampling,
)
from .core.simple_options import (
    build_base_options,
    clamp_thinking_budget_to_answer_room,
    resolve_sampling_params,
    thinking_budget_for_level,
)
from .core.transform_messages import transform_messages
from .core.transport import open_sse_stream
from .github_copilot_headers import (
    build_copilot_dynamic_headers,
    has_copilot_vision_input,
)
from .openai_compat import (
    ResolvedOpenAICompletionsCompat,
    get_compat,
    resolve_cache_retention,
)
from .openai_prompt_cache import clamp_open_ai_prompt_cache_key
from .openai_reasoning_details import (
    append_open_ai_reasoning_detail,
    is_open_ai_completions_reasoning_field,
    is_open_ai_reasoning_detail,
    parse_legacy_encrypted_reasoning_detail,
    parse_open_ai_reasoning_details,
)


class ChatCompletionToolParam(TypedDict, total=False):
    type: Literal["function", "custom"]
    function: dict[str, Any]
    custom: dict[str, Any]


def convert_tools(
    tools: list[Tool], compat: ResolvedOpenAICompletionsCompat
) -> list[ChatCompletionToolParam]:
    """Convert seed tools to OpenAI function tools, or grammar (custom) tools."""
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
        # Only include strict if the provider supports it. Some reject unknown fields.
        if compat["supportsStrictMode"] is not False:
            function["strict"] = strict if strict is not None else False
        converted.append({"type": "function", "function": function})
    return converted


def parse_chunk_usage(
    raw_usage: dict[str, Any], model: Model[Literal["openai-completions"]]
) -> Usage:
    """Parse streamed/non-streamed OpenAI usage into seed usage, with catalog cost.

    OpenAI/OpenRouter put cache reads in ``prompt_tokens_details.cached_tokens``,
    DeepSeek in ``prompt_cache_hit_tokens``, and Kimi in a top-level
    ``cached_tokens``. ``cache_write_tokens`` is separate where providers emit it,
    so writes are never subtracted from cache reads.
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
    # OpenAI completion_tokens already includes reasoning_tokens.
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
        apply_open_router_reported_cost(usage, raw_usage)  # type: ignore[arg-type]
    return usage


def map_stop_reason(reason: str | None) -> dict[str, Any]:
    """Map an OpenAI ``finish_reason`` to a stop reason and optional error message."""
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
    """Format an error payload from an OpenAI-compatible stream chunk.

    A gateway may end a stream with an error-only chunk instead of a
    ``finish_reason`` (for example magpie sends
    ``{"error": {"message": ..., "type": "api_error"}}``). Return the
    provider's own message so the adapter does not replace it with the generic
    missing-finish-reason error.
    """
    if isinstance(error, str):
        return error.strip() or "Provider reported a stream error"
    if isinstance(error, dict):
        message = error.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()
    return safe_json_stringify(error)


__all__ = [
    "ChatCompletionToolParam",
    "convert_tools",
    "map_stop_reason",
    "parse_chunk_usage",
]


# ---------------------------------------------------------------------------
# Request building (createClient headers, convertMessages, buildParams)
# ---------------------------------------------------------------------------


class OpenAICompletionsOptions(StreamOptions, total=False):
    """``StreamOptions`` plus OpenAI-completions request extras."""

    toolChoice: str | dict[str, Any]
    reasoningEffort: Literal["minimal", "low", "medium", "high", "xhigh", "max"]
    thinkingBudgets: ThinkingBudgets


class ConvertCompletionsMessagesOptions(TypedDict, total=False):
    grammarToolInputProperties: dict[str, str]


class CacheControl(TypedDict):
    type: Literal["ephemeral"]
    ttl: NotRequired[str]


@dataclass
class HttpClientConfig:
    """What ``createClient()`` hands the transport (replaces the OpenAI SDK client)."""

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
    """Identity, Copilot, session-affinity, model, and request headers, in that order."""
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

    # Merge options headers last so they can override defaults.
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
    add_cache_control_to_system_prompt(messages, cache_control)
    add_cache_control_to_last_tool(tools, cache_control)
    add_cache_control_to_last_conversation_message(messages, cache_control)


def add_cache_control_to_system_prompt(
    messages: list[dict[str, Any]], cache_control: CacheControl
) -> None:
    for message in messages:
        if message["role"] in ("system", "developer"):
            add_cache_control_to_instruction_message(message, cache_control)
            return


def add_cache_control_to_last_conversation_message(
    messages: list[dict[str, Any]], cache_control: CacheControl
) -> None:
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
    if not tools:
        return
    tools[-1]["cache_control"] = cache_control


def add_cache_control_to_instruction_message(
    message: dict[str, Any], cache_control: CacheControl
) -> bool:
    return add_cache_control_to_text_content(message, cache_control)


def add_cache_control_to_message(
    message: dict[str, Any], cache_control: CacheControl
) -> bool:
    if message["role"] in ("user", "assistant", "tool"):
        return add_cache_control_to_text_content(message, cache_control)
    return False


def add_cache_control_to_text_content(
    message: dict[str, Any], cache_control: CacheControl
) -> bool:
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
    """Whether a transcript contains a tool call or tool result."""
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
    """Convert a transcript to OpenAI chat completion messages."""
    options = options or {}
    normalized_context = resolve_transcript(
        context, compat.get("supportsMidConvoSystemMessages")
    )

    def normalize_tool_call_id(id: str) -> str:
        # Handle pipe-separated IDs from the OpenAI Responses API:
        # `{call_id}|{id}`, where `{id}` can be 400+ chars with special characters.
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

        # Some providers don't allow user messages directly after tool results.
        if (
            compat["requiresAssistantAfterToolResult"]
            and last_role == "toolResult"
            and msg["role"] == "user"
        ):
            params.append(
                {"role": "assistant", "content": "I have processed the tool results."}
            )

        if msg["role"] == "system":
            # transformMessages keeps system messages in order, so their position
            # matches the transcript.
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
                    # Convert thinking blocks to plain text (no tags, so models do not mimic them).
                    thinking_text = "\n\n".join(
                        sanitize_surrogates(block["thinking"])
                        for block in non_empty_thinking
                    )
                    assistant_msg["content"] = [
                        {"type": "text", "text": thinking_text},
                        *text_parts,
                    ]
                else:
                    # Send assistant content as a plain string: the standard wire format.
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

            # Skip assistant messages without content and tool calls: some providers
            # require "either content or tool_calls, but not none".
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


def build_params(
    model: Model[Literal["openai-completions"]],
    context: TranscriptContext,
    options: OpenAICompletionsOptions | None = None,
    compat: ResolvedOpenAICompletionsCompat | None = None,
    cache_retention: CacheRetention | None = None,
    grammar_tool_input_properties: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build the chat completions request body for one stream call."""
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

    if max_tokens_value := options.get("maxTokens"):
        if compatibility["maxTokensField"] == "max_tokens":
            # Deprecated by OpenAI, but some OpenAI-compatible providers only accept it.
            params["max_tokens"] = max_tokens_value
        else:
            params["max_completion_tokens"] = max_tokens_value

    if (temperature_value := options.get("temperature")) is not None:
        params["temperature"] = temperature_value

    if transcript_tools["requestTools"]:
        params["tools"] = convert_tools(transcript_tools["requestTools"], compatibility)
        if compatibility["zaiToolStream"]:
            params["tool_stream"] = True
    elif compatibility["requiresToolsWithToolHistory"] and has_tool_history(
        context["messages"]
    ):
        params["tools"] = []

    if cache_control is not None:
        apply_anthropic_cache_control(messages, params.get("tools"), cache_control)

    if tool_choice_value := options.get("toolChoice"):
        params["tool_choice"] = tool_choice_value

    if (vllm_priority_value := compatibility.get("vllmPriority")) is not None:
        params["priority"] = vllm_priority_value

    thinking_token_budget_field = resolve_thinking_token_budget_field(compatibility)
    thinking_budget = resolve_clamped_thinking_budget(model, options, params)
    reasoning_effort = options.get("reasoningEffort")
    thinking_format = compatibility["thinkingFormat"]
    level_map = cast("dict[str, Any]", model.get("thinkingLevelMap") or {})

    if thinking_format == "zai" and model.get("reasoning"):
        params["thinking"] = (
            {"type": "enabled", "clear_thinking": False}
            if reasoning_effort
            else {"type": "disabled"}
        )
        if reasoning_effort and compatibility["supportsReasoningEffort"]:
            mapped = level_map.get(reasoning_effort)
            effort = reasoning_effort if mapped is None else mapped
            if isinstance(effort, str):
                params["reasoning_effort"] = effort
    elif thinking_format == "qwen" and model.get("reasoning"):
        params["enable_thinking"] = bool(reasoning_effort)
        if reasoning_effort and compatibility["supportsReasoningEffort"]:
            effort = level_map.get(reasoning_effort) or reasoning_effort
            if isinstance(effort, str):
                params["reasoning_effort"] = effort
    elif thinking_format == "qwen-chat-template" and model.get("reasoning"):
        params["chat_template_kwargs"] = {
            "enable_thinking": bool(reasoning_effort),
            "preserve_thinking": True,
        }
    elif thinking_format == "chat-template" and model.get("reasoning"):
        chat_template_kwargs = build_chat_template_values(
            model, options, compatibility["chatTemplateKwargs"], thinking_budget
        )
        if chat_template_kwargs:
            params["chat_template_kwargs"] = chat_template_kwargs
    elif thinking_format == "baseten" and model.get("reasoning"):
        chat_template_args = build_chat_template_values(
            model, options, compatibility["chatTemplateArgs"], thinking_budget
        )
        if chat_template_args:
            params["chat_template_args"] = chat_template_args
        if compatibility["supportsReasoningEffort"]:
            mapped = (
                level_map.get(reasoning_effort)
                if reasoning_effort
                else level_map.get("off")
            )
            effort = reasoning_effort if mapped is None else mapped
            if isinstance(effort, str):
                params["reasoning_effort"] = effort
    elif thinking_format == "deepseek" and model.get("reasoning"):
        if reasoning_effort:
            params["thinking"] = {"type": "enabled"}
        elif level_map.get("off") is not None or "off" not in level_map:
            params["thinking"] = {"type": "disabled"}
        if reasoning_effort and compatibility["supportsReasoningEffort"]:
            params["reasoning_effort"] = (
                level_map.get(reasoning_effort) or reasoning_effort
            )
    elif thinking_format == "openrouter" and model.get("reasoning"):
        if reasoning_effort:
            params["reasoning"] = {
                "effort": level_map.get(reasoning_effort) or reasoning_effort
            }
        elif level_map.get("off") is not None or "off" not in level_map:
            params["reasoning"] = {"effort": level_map.get("off") or "none"}
    elif thinking_format == "ant-ling" and model.get("reasoning") and reasoning_effort:
        effort = level_map.get(reasoning_effort)
        if isinstance(effort, str):
            params["reasoning"] = {"effort": effort}
    elif thinking_format == "together" and model.get("reasoning"):
        params["reasoning"] = {"enabled": bool(reasoning_effort)}
        if reasoning_effort and compatibility["supportsReasoningEffort"]:
            params["reasoning_effort"] = (
                level_map.get(reasoning_effort) or reasoning_effort
            )
    elif thinking_format == "string-thinking" and model.get("reasoning"):
        if reasoning_effort:
            params["thinking"] = level_map.get(reasoning_effort) or reasoning_effort
        elif level_map.get("off") is not None or "off" not in level_map:
            params["thinking"] = level_map.get("off") or "none"
    elif (
        reasoning_effort
        and model.get("reasoning")
        and compatibility["supportsReasoningEffort"]
    ):
        params["reasoning_effort"] = level_map.get(reasoning_effort) or reasoning_effort
    elif (
        not reasoning_effort
        and model.get("reasoning")
        and compatibility["supportsReasoningEffort"]
    ):
        off_value = level_map.get("off")
        if isinstance(off_value, str):
            params["reasoning_effort"] = off_value

    # Cap reasoning with a top-level budget field. Independent of thinkingFormat:
    # the same server can serve zai, qwen or chat-template models.
    if thinking_token_budget_field and thinking_budget is not None:
        params[thinking_token_budget_field] = thinking_budget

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

    # Last, so model and request sampling parameters override named request fields.
    sampling_params = resolve_sampling_params(
        model, reasoning_effort or "off", options.get("samplingParams")
    )
    if sampling_params:
        params.update(sampling_params)

    return params


# ---------------------------------------------------------------------------
# Streaming
# ---------------------------------------------------------------------------


def has_header(headers: ProviderHeaders | None, name: str) -> bool:
    if not headers:
        return False
    expected = name.lower()
    for key, value in headers.items():
        if key.lower() == expected and value is not None and value.strip():
            return True
    return False


def get_client_api_key(
    provider: str, api_key: str | None, headers: ProviderHeaders | None
) -> str:
    if api_key:
        return api_key
    if has_header(headers, "authorization") or has_header(
        headers, "cf-aig-authorization"
    ):
        return "unused"
    raise RuntimeError(f"No API key for provider: {provider}")


def create_assistant_message(
    model: Model[Literal["openai-completions"]],
) -> AssistantMessage:
    return {
        "role": "assistant",
        "content": [],
        "api": model["api"],
        "provider": model["provider"],
        "model": model["id"],
        "usage": {
            "input": 0,
            "output": 0,
            "cacheRead": 0,
            "cacheWrite": 0,
            "totalTokens": 0,
            "cost": {
                "input": 0,
                "output": 0,
                "cacheRead": 0,
                "cacheWrite": 0,
                "total": 0,
            },
        },
        "stopReason": "pending",
        "timestamp": int(time.time() * 1000),
    }


async def _maybe_await(value: Any) -> Any:
    if isinstance(value, Awaitable):
        return await value
    return value


def stream(
    model: Model[Literal["openai-completions"]],
    context: TranscriptContext,
    options: OpenAICompletionsOptions | None = None,
) -> AssistantMessageEventStream:
    """Stream a chat completion, normalizing chunks into seed events."""
    options = options or {}
    output = create_assistant_message(model)
    event_stream = AssistantMessageEventStream()

    async def run() -> None:
        # `reasoning_details` are replay metadata, not user-visible stream deltas.
        # Keep them in memory during streaming and serialize once when the block is
        # finalized.
        streamed_reasoning_details: list[dict[str, Any]] | None = None

        def apply_streamed_reasoning_details(block: dict[str, Any]) -> None:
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

            retry_options: ProviderRetryOptions = {}
            if (max_retries_value := options.get("maxRetries")) is not None:
                retry_options["maxRetries"] = max_retries_value
            if (max_retry_delay_ms_value := options.get("maxRetryDelayMs")) is not None:
                retry_options["maxRetryDelayMs"] = max_retry_delay_ms_value
            if (signal_value := options.get("signal")) is not None:
                retry_options["signal"] = signal_value

            url = client.base_url.rstrip("/") + "/chat/completions"
            headers = {
                **client.default_headers,
                "Authorization": f"Bearer {client.api_key}",
            }
            headers.setdefault("Content-Type", "application/json")

            on_response = options.get("onResponse")

            def opened(status: int, response_headers: dict[str, str]) -> None:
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
                for item_index, candidate in enumerate(blocks):
                    if candidate is block:
                        return item_index
                return -1

            def custom_input(property_: str) -> dict[str, Any]:
                return {
                    "kind": "custom",
                    "property": property_,
                    "buffer": GrammarToolInputJsonBuffer(),
                }

            def finish_block(block: dict[str, Any]) -> None:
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

            async for sse_event in opened_stream:
                data = sse_event.data
                if not data or data.strip() == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                on_provider_stream_event = options.get("onProviderStreamEvent")
                if on_provider_stream_event is not None:
                    await _maybe_await(
                        on_provider_stream_event(chunk, cast("Model[Any]", model))
                    )
                if not isinstance(chunk, dict):
                    continue

                # An OpenAI-compatible gateway can end the stream with an
                # error-only chunk (no choices, no finish_reason). Raise it here
                # so the provider's message reaches the user instead of being
                # replaced by the missing-finish-reason check below.
                stream_error = chunk.get("error")
                if stream_error is None and chunk.get("type") == "error":
                    stream_error = chunk
                if stream_error is not None:
                    raise RuntimeError(format_stream_error(stream_error))

                # OpenAI documents ChatCompletionChunk.id as the unique completion
                # identifier, and each chunk of a streamed completion carries it.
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

                # Fallback: some providers (e.g. Moonshot) return usage in
                # choice.usage instead of the standard chunk.usage.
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

                # Handle reasoning before content: some proxies aggregate reasoning
                # and answer into one delta, and the thinking block must come first.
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
                        # Keep provider replay data in the signature slot. OpenRouter
                        # streams reasoning_details as deltas: consecutive text/summary
                        # deltas are merged, encrypted entries stay discrete.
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
        except Exception as error:  # noqa: BLE001 - encoded in the stream, like the TS version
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
            # Some providers via OpenRouter give additional information in this field.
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
    """Stream with reasoning effort derived from a seed thinking level."""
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

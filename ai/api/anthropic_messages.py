"""Message and request conversion for the Anthropic Messages API.

Holds the Claude Code compatibility layer, message and tool conversion,
beta-feature selection, ``buildParams()``, SSE decoding, federation auth, and the
streaming loop.
"""

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, NotRequired, TypedDict, cast

from ..model.models_cost import calculate_cost
from ..providers.model_schema import CacheRetention
from ..session_resources import register_session_resource_cleanup
from ..types import (
    AnyModel,
    AssistantMessageEvent,
    ImageContent,
    Model,
    ProviderEnv,
    ProviderHeaders,
    SimpleStreamOptions,
    StreamOptions,
    TextContent,
    Tool,
    ToolCall,
    ToolResultMessage,
    TranscriptContext,
)
from ..utils.diagnostics import append_assistant_message_diagnostic
from ..utils.error_body import with_cause_detail
from ..utils.event_stream import AssistantMessageEventStream
from ..utils.hash import short_hash
from ..utils.identity import ClientIdentity, get_identity_headers
from ..utils.json_parse import parse_json_with_repair
from ..utils.openrouter_cost import (
    OpenRouterUsageAccounting,
    apply_open_router_reported_cost,
    is_open_router_model,
)
from ..utils.provider_env import get_provider_env_value
from ..utils.provider_retry import ProviderRetryOptions
from ..utils.sanitize_unicode import sanitize_surrogates
from ..utils.streaming_json import ToolCallArgumentsStream
from ..utils.text import get_system_message_text, render_system_message_update
from ..utils.transcript import (
    get_current_tools,
    get_initial_system_message,
    resolve_transcript,
)
from .core.constrained_sampling import (
    get_json_schema_tool_parameters,
    prefers_json_schema_strict_sampling,
    resolve_json_schema_strict_sampling,
)
from .core.simple_options import (
    adjust_max_tokens_for_thinking,
    build_base_options,
    clamp_max_tokens_to_context,
)
from .core.transform_messages import split_error_tool_result_images, transform_messages
from .core.transport import HttpStatusError, open_line_stream
from .github_copilot_headers import (
    build_copilot_dynamic_headers,
    has_copilot_vision_input,
)
from .strict_tool_limits import (
    has_exceeded_strict_tool_limits,
    is_strict_tool_limit_error_message,
    mark_strict_tool_limits_exceeded,
)

type AnthropicEffort = Literal["low", "medium", "high", "xhigh", "max"]
type AnthropicThinkingDisplay = Literal["summarized", "omitted"]

FINE_GRAINED_TOOL_STREAMING_BETA = "fine-grained-tool-streaming-2025-05-14"
INTERLEAVED_THINKING_BETA = "interleaved-thinking-2025-05-14"
SERVER_SIDE_FALLBACK_BETA = "server-side-fallback-2026-07-01"
MID_CONVERSATION_OUTPUT_CONFIG_BETA = "mid-conversation-output-config-2026-07-01"
THINKING_BINDING_CONTROLS_BETA = "thinking-binding-controls-2026-08-01"
INLINE_TOOLS_BETA = "inline-tools-2026-09-15"
MESSAGE_THREADS_BETA = "message-threads-2026-08-12"

#: Stable deferred tool declared whenever native tool changes are in use.
#:
#: Anthropic adds hidden prompt scaffolding for mid-conversation tool changes;
#: declaring this placeholder from the first request keeps that scaffolding in
#: the cached prefix, so the first tool change does not invalidate the cache.
DEFERRED_TOOL_PLACEHOLDER: dict[str, Any] = {
    "name": "__pi_deferred_placeholder__",
    "description": "Reserved placeholder. Never available. Never call this.",
    "input_schema": {"type": "object", "properties": {}, "required": []},
    "defer_loading": True,
}

# Stealth mode: mimic Claude Code's tool naming exactly.
claude_code_version = "2.1.322"
claude_code_tools = [
    "Read",
    "Write",
    "Edit",
    "Bash",
    "Grep",
    "Glob",
    "AskUserQuestion",
    "EnterPlanMode",
    "ExitPlanMode",
    "KillShell",
    "NotebookEdit",
    "Skill",
    "Task",
    "TaskOutput",
    "TodoWrite",
    "WebFetch",
    "WebSearch",
]
cc_tool_lookup = {name.lower(): name for name in claude_code_tools}


def to_claude_code_name(name: str) -> str:
    return cc_tool_lookup.get(name.lower(), name)


def from_claude_code_name(name: str, tools: list[Tool] | None = None) -> str:
    if tools:
        lower_name = name.lower()
        for tool in tools:
            if tool["name"].lower() == lower_name:
                return tool["name"]
    return name


class AnthropicOptions(StreamOptions, total=False):
    thinkingEnabled: bool
    thinkingBudgetTokens: int
    effort: AnthropicEffort
    thinkingDisplay: AnthropicThinkingDisplay
    interleavedThinking: bool
    toolChoice: str | dict[str, Any]
    client: Any


def resolve_cache_retention(
    cache_retention: CacheRetention | None = None, env: ProviderEnv | None = None
) -> CacheRetention:
    if cache_retention:
        return cache_retention
    if get_provider_env_value("SEED_CACHE_RETENTION", env) == "long":
        return "long"
    return "short"


def get_cache_control(
    model: Model[Literal["anthropic-messages"]],
    cache_retention: CacheRetention | None = None,
    env: ProviderEnv | None = None,
) -> dict[str, Any]:
    retention = resolve_cache_retention(cache_retention, env)
    if retention == "none":
        return {"retention": retention}
    ttl = (
        "1h"
        if retention == "long"
        and get_anthropic_compat(model)["supportsLongCacheRetention"]
        else None
    )
    cache_control: dict[str, Any] = {"type": "ephemeral"}
    if ttl:
        cache_control["ttl"] = ttl
    return {"retention": retention, "cacheControl": cache_control}


class AnthropicCompatResolved(TypedDict):
    supportsEagerToolInputStreaming: bool
    supportsLongCacheRetention: bool
    sendSessionAffinityHeaders: bool
    sessionAffinityFormat: NotRequired[
        Literal["openai", "openai-nosession", "openrouter"]
    ]
    supportsCacheControlOnTools: bool
    supportsTemperature: bool
    allowEmptySignature: bool
    supportsStrictTools: bool
    supportsMidConvoSystemMessages: bool
    supportsMidConvoToolChanges: bool
    supportsMessageThreads: bool


def get_anthropic_compat(
    model: Model[Literal["anthropic-messages"]],
) -> AnthropicCompatResolved:
    compat: dict[str, Any] = cast("dict[str, Any]", model.get("compat") or {})
    is_open_router = (
        model["provider"] == "openrouter" or "openrouter.ai" in model["baseUrl"]
    )
    resolved: AnthropicCompatResolved = {
        "supportsEagerToolInputStreaming": compat.get(
            "supportsEagerToolInputStreaming", True
        ),
        "supportsLongCacheRetention": compat.get("supportsLongCacheRetention", True),
        "sendSessionAffinityHeaders": compat.get(
            "sendSessionAffinityHeaders", is_open_router
        ),
        "supportsCacheControlOnTools": compat.get("supportsCacheControlOnTools", True),
        "supportsTemperature": compat.get("supportsTemperature", True),
        "allowEmptySignature": compat.get("allowEmptySignature", False),
        "supportsStrictTools": compat.get("supportsStrictTools", False),
        "supportsMidConvoSystemMessages": compat.get(
            "supportsMidConvoSystemMessages", False
        ),
        "supportsMidConvoToolChanges": compat.get("supportsMidConvoToolChanges", False),
        # Gateways that drop unknown request fields would silently turn a
        # `continue` into a request without the earlier conversation, so the
        # default is limited to Anthropic's own endpoint.
        "supportsMessageThreads": compat.get(
            "supportsMessageThreads", "api.anthropic.com" in model["baseUrl"]
        ),
    }
    session_affinity_format = cast(
        "Literal['openai', 'openai-nosession', 'openrouter'] | None",
        compat.get("sessionAffinityFormat")
        or ("openrouter" if is_open_router else None),
    )
    if session_affinity_format is not None:
        resolved["sessionAffinityFormat"] = session_affinity_format
    return resolved


def should_use_server_side_fallback_beta(
    model: Model[Literal["anthropic-messages"]],
) -> bool:
    compat: dict[str, Any] = cast("dict[str, Any]", model.get("compat") or {})
    return len(compat.get("allowedFallbackModels") or []) > 0


def convert_image_block(image: ImageContent) -> dict[str, Any]:
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": image["mimeType"],
            "data": image["data"],
        },
    }


def convert_content_blocks(
    content: list[TextContent | ImageContent],
) -> str | list[dict[str, Any]]:
    """Convert content blocks to the Anthropic API format."""
    has_images = any(block["type"] == "image" for block in content)
    if not has_images:
        return sanitize_surrogates(
            "\n".join(block["text"] for block in content if block["type"] == "text")
        )

    blocks: list[dict[str, Any]] = [
        {"type": "text", "text": sanitize_surrogates(block["text"])}
        if block["type"] == "text"
        else convert_image_block(block)
        for block in content
    ]
    # If only images (no text), add a placeholder text block.
    if not any(block["type"] == "text" for block in blocks):
        blocks.insert(0, {"type": "text", "text": "(see attached image)"})
    return blocks


def is_o_auth_token(api_key: str) -> bool:
    return "sk-ant-oat" in api_key


def normalize_tool_call_id(id: str) -> str:
    """Normalize tool call IDs to Anthropic's required pattern and length."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", id)[:64]


def convert_tool_result(
    msg: ToolResultMessage, content: list[TextContent | ImageContent] | None = None
) -> dict[str, Any]:
    return {
        "type": "tool_result",
        "tool_use_id": msg["toolCallId"],
        "content": convert_content_blocks(
            content if content is not None else msg["content"]
        ),
        "is_error": msg["isError"],
    }


@dataclass
class ConvertedAnthropicMessages:
    messages: list[dict[str, Any]] = field(default_factory=list)
    assistant_levels: dict[int, AnthropicEffort] = field(default_factory=dict)


def convert_messages(
    transformed_messages: list[Any],
    is_o_auth_token: bool,
    cache_control: dict[str, Any] | None = None,
    allow_empty_signature: bool = False,
    managed_provider: str | None = None,
    convert_tool_definitions: Any = None,
) -> ConvertedAnthropicMessages:
    """Convert a transcript to Anthropic message params."""
    params: list[dict[str, Any]] = []
    assistant_levels: dict[int, AnthropicEffort] = {}
    # Later system messages are held back and emitted directly before the next
    # assistant message that is sent (or at the end of the transcript).
    pending_system_messages: list[dict[str, Any]] = []

    def flush_pending_system_messages() -> None:
        params.extend(pending_system_messages)
        pending_system_messages.clear()

    index = 0
    while index < len(transformed_messages):
        msg = transformed_messages[index]

        if msg["role"] == "system":
            # Later system messages only reach this point when the model accepts
            # them natively; otherwise the transcript was collapsed beforehand.
            text = render_system_message_update(msg)
            blocks: list[dict[str, Any]] = []
            if text:
                blocks.append({"type": "text", "text": sanitize_surrogates(text)})
            if convert_tool_definitions is not None:
                added = msg.get("toolsAdded") or []
                redefined = {tool["name"] for tool in added}
                for tool in msg.get("toolsRemoved") or []:
                    # A new definition under the same name replaces the old one.
                    if tool["name"] in redefined:
                        continue
                    blocks.append(
                        {
                            "type": "tool_removal",
                            "tool": {
                                "type": "tool_reference",
                                "name": to_claude_code_name(tool["name"])
                                if is_o_auth_token
                                else tool["name"],
                            },
                        }
                    )
                blocks.extend(
                    {
                        "type": "tool_addition",
                        "tool": {
                            "type": "tool_definition",
                            "definition": definition,
                        },
                    }
                    for definition in convert_tool_definitions(added)
                )
            if blocks:
                pending_system_messages.append({"role": "system", "content": blocks})

        elif msg["role"] == "user":
            if isinstance(msg["content"], str):
                if msg["content"].strip():
                    params.append(
                        {"role": "user", "content": sanitize_surrogates(msg["content"])}
                    )
            else:
                blocks = [
                    {"type": "text", "text": sanitize_surrogates(item["text"])}
                    if item["type"] == "text"
                    else convert_image_block(item)
                    for item in msg["content"]
                ]
                filtered_blocks = [
                    block
                    for block in blocks
                    if block["type"] != "text" or block["text"].strip()
                ]
                if not filtered_blocks:
                    index += 1
                    continue
                params.append({"role": "user", "content": filtered_blocks})

        elif msg["role"] == "assistant":
            blocks = []
            for block in msg["content"]:
                if block["type"] == "text":
                    if not block["text"].strip():
                        continue
                    blocks.append(
                        {"type": "text", "text": sanitize_surrogates(block["text"])}
                    )
                elif block["type"] == "thinking":
                    # Redacted thinking: pass the opaque payload back.
                    if block.get("redacted"):
                        redacted_block: dict[str, Any] = {"type": "redacted_thinking"}
                        if (
                            thinking_signature_value := block.get("thinkingSignature")
                        ) is not None:
                            redacted_block["data"] = thinking_signature_value
                        blocks.append(redacted_block)
                        continue
                    thinking_signature = block.get("thinkingSignature")
                    has_thinking_signature = bool(
                        thinking_signature and thinking_signature.strip()
                    )
                    if not block["thinking"].strip() and not has_thinking_signature:
                        continue
                    # If the signature is missing (e.g. from an aborted stream),
                    # convert to plain text unless the model accepts empty ones.
                    if not has_thinking_signature:
                        if allow_empty_signature:
                            blocks.append(
                                {
                                    "type": "thinking",
                                    "thinking": sanitize_surrogates(block["thinking"]),
                                    "signature": "",
                                }
                            )
                        else:
                            blocks.append(
                                {
                                    "type": "text",
                                    "text": sanitize_surrogates(block["thinking"]),
                                }
                            )
                    else:
                        blocks.append(
                            {
                                "type": "thinking",
                                "thinking": sanitize_surrogates(block["thinking"]),
                                "signature": thinking_signature,
                            }
                        )
                elif block["type"] == "toolCall":
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": block["id"],
                            "name": to_claude_code_name(block["name"])
                            if is_o_auth_token
                            else block["name"],
                            "input": block.get("arguments") or {},
                        }
                    )
            if not blocks:
                index += 1
                continue
            flush_pending_system_messages()
            message_index = len(params)
            params.append({"role": "assistant", "content": blocks})
            if (
                managed_provider is not None
                and msg["api"] == "anthropic-messages"
                and msg["provider"] == managed_provider
                and is_anthropic_effort(msg.get("providerThinkingLevel"))
            ):
                assistant_levels[message_index] = msg["providerThinkingLevel"]

        elif msg["role"] == "toolResult":
            tool_results: list[dict[str, Any]] = []
            # Anthropic rejects error tool results that contain anything but
            # text, so their images follow all tool results of the turn.
            error_images: list[dict[str, Any]] = []
            next_index = index
            while (
                next_index < len(transformed_messages)
                and transformed_messages[next_index]["role"] == "toolResult"
            ):
                tool_msg = transformed_messages[next_index]
                split = split_error_tool_result_images(tool_msg)
                tool_results.append(
                    convert_tool_result(
                        tool_msg,
                        cast("list[TextContent | ImageContent]", split["content"])
                        if split
                        else None,
                    )
                )
                if split:
                    error_images.append({"type": "text", "text": split["caption"]})
                    error_images.extend(
                        convert_image_block(image) for image in split["images"]
                    )
                next_index += 1

            index = next_index - 1
            params.append({"role": "user", "content": [*tool_results, *error_images]})

        index += 1

    flush_pending_system_messages()

    # Add cache_control to the last user or system message to cache conversation history.
    if cache_control is not None and params:
        last_message = params[-1]
        if last_message["role"] in ("user", "system"):
            content = last_message.get("content")
            if isinstance(content, list) and content:
                last_block = content[-1]
                if isinstance(last_block, dict) and last_block.get("type") in (
                    "text",
                    "image",
                    "tool_result",
                    "tool_addition",
                    "tool_removal",
                ):
                    last_block["cache_control"] = cache_control
            elif isinstance(content, str):
                last_message["content"] = [
                    {"type": "text", "text": content, "cache_control": cache_control}
                ]

    return ConvertedAnthropicMessages(params, assistant_levels)


def is_anthropic_effort(value: Any) -> bool:
    return value in ("low", "medium", "high", "xhigh", "max")


def insert_thinking_level_messages(
    converted: ConvertedAnthropicMessages, active_effort: AnthropicEffort
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for message_index, message in enumerate(converted.messages):
        historical_effort = converted.assistant_levels.get(message_index)
        if historical_effort is not None:
            messages.append(
                {
                    "role": "system",
                    "content": [],
                    "output_config": {"effort": historical_effort},
                }
            )
        messages.append(message)
    messages.append(
        {"role": "system", "content": [], "output_config": {"effort": active_effort}}
    )
    return messages


def should_use_fine_grained_tool_streaming_beta(
    model: Model[Literal["anthropic-messages"]], context: TranscriptContext
) -> bool:
    return (
        bool(get_current_tools(context["messages"]))
        and not get_anthropic_compat(model)["supportsEagerToolInputStreaming"]
    )


# Keywords Anthropic strict tool use rejects with a 400 for the whole request.
ANTHROPIC_STRICT_UNSUPPORTED_KEYWORDS = {
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "maxItems",
    "uniqueItems",
    "minContains",
    "maxContains",
    "minProperties",
    "maxProperties",
}
ANTHROPIC_STRICT_STRING_FORMATS = {
    "date-time",
    "time",
    "date",
    "duration",
    "email",
    "hostname",
    "uri",
    "ipv4",
    "ipv6",
    "uuid",
}


def is_anthropic_strict_unsupported_keyword(key: str, value: Any) -> bool:
    if key in ANTHROPIC_STRICT_UNSUPPORTED_KEYWORDS:
        return True
    if key == "minItems":
        return value not in (0, 1)
    if key == "format":
        return (
            not isinstance(value, str) or value not in ANTHROPIC_STRICT_STRING_FORMATS
        )
    return False


def convert_tools(
    tools: list[Tool],
    is_o_auth_token: bool,
    supports_eager_tool_input_streaming: bool,
    supports_strict_tools: bool,
    cache_control: dict[str, Any] | None = None,
    disable_preferred_strict_tools: bool = False,
) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for index, tool in enumerate(tools):
        strict = (
            None
            if disable_preferred_strict_tools
            and prefers_json_schema_strict_sampling(tool)
            else resolve_json_schema_strict_sampling(
                tool, supports_strict_tools, is_anthropic_strict_unsupported_keyword
            )
        )
        parameters = get_json_schema_tool_parameters(tool, strict)
        schema: dict[str, Any] = parameters if isinstance(parameters, dict) else {}
        # Keep shared definitions so property $refs still resolve, and
        # additionalProperties so the model knows whether extra arguments are
        # allowed. Other root keywords stay out: Anthropic rejects root
        # anyOf/oneOf/allOf with a 400.
        legacy_input_schema: dict[str, Any] = {
            "type": "object",
            "properties": schema.get("properties") or {},
            "required": schema.get("required") or [],
        }
        if (
            additional_properties_value := schema.get("additionalProperties")
        ) is not None:
            legacy_input_schema["additionalProperties"] = additional_properties_value
        if schema.get("$defs") is not None:
            legacy_input_schema["$defs"] = schema["$defs"]
        if (definitions_value := schema.get("definitions")) is not None:
            legacy_input_schema["definitions"] = definitions_value
        input_schema = (
            {**cast("dict[str, Any]", parameters), **legacy_input_schema}
            if strict is True
            else legacy_input_schema
        )

        definition: dict[str, Any] = {
            "name": to_claude_code_name(tool["name"])
            if is_o_auth_token
            else tool["name"],
            "description": tool["description"],
            "input_schema": input_schema,
        }
        if supports_eager_tool_input_streaming:
            definition["eager_input_streaming"] = True
        if strict is True:
            definition["strict"] = True
        if cache_control is not None and index == len(tools) - 1:
            definition["cache_control"] = cache_control
        converted.append(definition)
    return converted


def map_stop_reason(
    reason: str, stop_details: dict[str, Any] | None = None
) -> dict[str, Any]:
    if reason == "end_turn":
        return {"stopReason": "stop"}
    if reason == "max_tokens":
        return {"stopReason": "length"}
    if reason == "tool_use":
        return {"stopReason": "toolUse"}
    if reason == "refusal":
        return {
            "stopReason": "error",
            "errorMessage": (stop_details or {}).get("explanation")
            or "The model refused to complete the request",
        }
    if reason == "pause_turn":
        return {"stopReason": "stop"}
    if reason == "stop_sequence":
        return {"stopReason": "stop"}
    if reason == "sensitive":
        return {
            "stopReason": "error",
            "errorMessage": "Provider stopped with: sensitive",
        }
    raise RuntimeError(f"Unhandled stop reason: {reason}")


def map_thinking_level_to_effort(
    model: Model[Literal["anthropic-messages"]], level: str | None
) -> AnthropicEffort:
    mapped = (model.get("thinkingLevelMap") or {}).get(level) if level else None
    if isinstance(mapped, str):
        return cast("AnthropicEffort", mapped)
    if level in ("minimal", "low"):
        return "low"
    if level == "medium":
        return "medium"
    return "high"


class BetaFeatureFlags(TypedDict, total=False):
    isOAuthToken: bool
    # Tool changes are sent as native tool_addition / tool_removal blocks.
    nativeToolChanges: bool
    # The session uses message threads.
    messageThreads: bool


def get_beta_features(
    model: Model[Literal["anthropic-messages"]],
    context: TranscriptContext,
    options: AnthropicOptions | None,
    flags: BetaFeatureFlags,
) -> list[str]:
    configured_features: str | None | Literal["unset"] = "unset"
    for headers in (model.get("headers"), (options or {}).get("headers")):
        for name, value in (headers or {}).items():
            if name.lower() == "anthropic-beta":
                configured_features = value
    if configured_features is None:
        return []
    if configured_features != "unset":
        return list(
            dict.fromkeys(
                feature.strip()
                for feature in str(configured_features).split(",")
                if feature.strip()
            )
        )

    options = options or {}
    features: list[str] = []
    if flags.get("isOAuthToken"):
        features.extend(["claude-code-20250219", "oauth-2025-04-20"])
    if should_use_fine_grained_tool_streaming_beta(model, context):
        features.append(FINE_GRAINED_TOOL_STREAMING_BETA)
    compat: dict[str, Any] = cast("dict[str, Any]", model.get("compat") or {})
    if (
        model.get("reasoning")
        and options.get("thinkingEnabled") is True
        and options.get("interleavedThinking", True)
        and compat.get("forceAdaptiveThinking") is not True
    ):
        features.append(INTERLEAVED_THINKING_BETA)
    if should_use_server_side_fallback_beta(model):
        features.append(SERVER_SIDE_FALLBACK_BETA)
    if compat.get("supportsMidConvoEffort") is True:
        features.extend(
            [MID_CONVERSATION_OUTPUT_CONFIG_BETA, THINKING_BINDING_CONTROLS_BETA]
        )
    if flags.get("nativeToolChanges"):
        features.append(INLINE_TOOLS_BETA)
    if flags.get("messageThreads"):
        features.append(MESSAGE_THREADS_BETA)
    return list(dict.fromkeys(features))


class BuildParamsFlags(TypedDict, total=False):
    # Send strict: "prefer" tools without strict schemas after Anthropic
    # rejected them in this request or session.
    disablePreferredStrictTools: bool
    # The session uses message threads, so the threads beta is sent.
    messageThreads: bool


def build_params(
    model: Model[Literal["anthropic-messages"]],
    context: TranscriptContext,
    is_o_auth_token: bool,
    options: AnthropicOptions | None,
    flags: BuildParamsFlags,
) -> dict[str, Any]:
    """Build the Messages API request; returns params plus bookkeeping fields."""
    options = options or {}
    cache = get_cache_control(model, options.get("cacheRetention"), options.get("env"))
    cache_control = cache.get("cacheControl")
    compat = get_anthropic_compat(model)
    initial_system_message = get_initial_system_message(context["messages"])
    initial_system_text = (
        get_system_message_text(initial_system_message)
        if initial_system_message
        else ""
    )
    transformed_messages: list[Any] = transform_messages(
        context["messages"],
        cast("Model[Any]", model),
        lambda id, _m, _s: normalize_tool_call_id(id),
    )
    conversation_messages = (
        transformed_messages[1:] if initial_system_message else transformed_messages
    )

    has_preferred_strict_tools = {"value": False}
    compat_raw: dict[str, Any] = cast("dict[str, Any]", model.get("compat") or {})

    def convert_tool_definitions(
        tools: list[Tool], tool_cache_control: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        definitions = convert_tools(
            tools,
            is_o_auth_token,
            compat["supportsEagerToolInputStreaming"],
            compat["supportsStrictTools"],
            tool_cache_control,
            flags.get("disablePreferredStrictTools", False),
        )
        for definition, tool in zip(definitions, tools, strict=False):
            if definition.get("strict") is True and prefers_json_schema_strict_sampling(
                tool
            ):
                has_preferred_strict_tools["value"] = True
        return definitions

    initial_tools = (
        cast("dict[str, Any]", initial_system_message or {}).get("toolsAdded") or []
    )
    native_tool_changes = (
        compat["supportsMidConvoSystemMessages"]
        and compat["supportsMidConvoToolChanges"]
        and bool(initial_tools)
    )
    thinking_disabled = (
        model.get("reasoning")
        and options.get("thinkingEnabled") is False
        and (model.get("thinkingLevelMap") or {}).get("off") is not None
    )
    # Effort cannot change between messages while thinking is disabled, so "off"
    # sends no effort markers.
    effort_messages = (
        compat_raw.get("supportsMidConvoEffort") is True and not thinking_disabled
    )
    converted = convert_messages(
        conversation_messages,
        is_o_auth_token,
        cache_control,
        compat["allowEmptySignature"],
        model["provider"] if effort_messages else None,
        convert_tool_definitions if native_tool_changes else None,
    )
    active_effort: AnthropicEffort = options.get("effort") or "high"
    beta_features = get_beta_features(
        model,
        context,
        options,
        {
            "isOAuthToken": is_o_auth_token,
            "nativeToolChanges": native_tool_changes,
            "messageThreads": flags.get("messageThreads", False),
        },
    )

    params: dict[str, Any] = {
        "model": model["id"],
        "messages": insert_thinking_level_messages(converted, active_effort)
        if effort_messages
        else converted.messages,
        "max_tokens": options.get("maxTokens") or model["maxTokens"],
        "stream": True,
    }
    if beta_features:
        params["betas"] = beta_features

    # For OAuth tokens, we MUST include the Claude Code identity.
    if is_o_auth_token:
        system: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": "You are Claude Code, Anthropic's official CLI for Claude.",
            }
        ]
        if cache_control is not None:
            system[0]["cache_control"] = cache_control
        if initial_system_text:
            block: dict[str, Any] = {
                "type": "text",
                "text": sanitize_surrogates(initial_system_text),
            }
            if cache_control is not None:
                block["cache_control"] = cache_control
            system.append(block)
        params["system"] = system
    elif initial_system_text:
        block = {"type": "text", "text": sanitize_surrogates(initial_system_text)}
        if cache_control is not None:
            block["cache_control"] = cache_control
        params["system"] = [block]

    # Temperature is incompatible with extended thinking and unsupported on
    # Claude Opus 4.7+.
    temperature_value = options.get("temperature")
    if (
        temperature_value is not None
        and not options.get("thinkingEnabled")
        and compat_raw.get("supportsMidConvoEffort") is not True
        and compat["supportsTemperature"]
    ):
        params["temperature"] = temperature_value

    tool_cache_control = (
        cache_control if compat["supportsCacheControlOnTools"] else None
    )
    if native_tool_changes:
        # Initial tools stay active with the cache breakpoint on the last one,
        # followed by the placeholder. The list never changes afterwards.
        params["tools"] = [
            *convert_tool_definitions(initial_tools, tool_cache_control),
            DEFERRED_TOOL_PLACEHOLDER,
        ]
    else:
        current_tools = get_current_tools(context["messages"])
        if current_tools:
            params["tools"] = convert_tool_definitions(
                current_tools, tool_cache_control
            )

    if thinking_disabled:
        # No effort is sent, so the model default applies. Anthropic rejects
        # `block_binding` with disabled thinking.
        params["thinking"] = {"type": "disabled"}
    elif effort_messages:
        # Managed effort models use adaptive thinking so prefix mismatches can
        # be dropped instead of surfacing as persistent 400 responses.
        params["thinking"] = {
            "type": "adaptive",
            "display": options.get("thinkingDisplay") or "summarized",
            "block_binding": {"prefix_mismatch_behavior": "drop_block"},
        }
        # Effort markers set the level for every reply. The top-level effort is
        # part of the cached prompt, so it stays fixed at "low": organizations
        # can cap effort and reject requests above the cap.
        params["output_config"] = {"effort": "low"}
    elif model.get("reasoning") and options.get("thinkingEnabled"):
        display = options.get("thinkingDisplay") or "summarized"
        if compat_raw.get("forceAdaptiveThinking") is True:
            params["thinking"] = {"type": "adaptive", "display": display}
            if effort_value := options.get("effort"):
                params["output_config"] = {"effort": effort_value}
        else:
            params["thinking"] = {
                "type": "enabled",
                "budget_tokens": options.get("thinkingBudgetTokens") or 1024,
                "display": display,
            }

    if metadata_value := options.get("metadata"):
        user_id = metadata_value.get("user_id")
        if isinstance(user_id, str):
            params["metadata"] = {"user_id": user_id}

    if tool_choice_value := options.get("toolChoice"):
        tool_choice = tool_choice_value
        params["tool_choice"] = (
            {"type": tool_choice} if isinstance(tool_choice, str) else tool_choice
        )

    allowed_fallback_models = compat_raw.get("allowedFallbackModels")
    if allowed_fallback_models:
        params["fallbacks"] = [
            {"model": fallback["model"]} for fallback in allowed_fallback_models
        ]

    return {
        "params": params,
        "hasPreferredStrictTools": has_preferred_strict_tools["value"],
        "providerThinkingLevel": active_effort if effort_messages else None,
    }


__all__ = [
    "ANTHROPIC_STRICT_STRING_FORMATS",
    "ANTHROPIC_STRICT_UNSUPPORTED_KEYWORDS",
    "DEFERRED_TOOL_PLACEHOLDER",
    "FINE_GRAINED_TOOL_STREAMING_BETA",
    "INLINE_TOOLS_BETA",
    "INTERLEAVED_THINKING_BETA",
    "MESSAGE_THREADS_BETA",
    "MID_CONVERSATION_OUTPUT_CONFIG_BETA",
    "SERVER_SIDE_FALLBACK_BETA",
    "THINKING_BINDING_CONTROLS_BETA",
    "AnthropicCompatResolved",
    "AnthropicEffort",
    "AnthropicOptions",
    "AnthropicThinkingDisplay",
    "BetaFeatureFlags",
    "BuildParamsFlags",
    "ConvertedAnthropicMessages",
    "build_params",
    "claude_code_tools",
    "claude_code_version",
    "convert_content_blocks",
    "convert_image_block",
    "convert_messages",
    "convert_tool_result",
    "convert_tools",
    "from_claude_code_name",
    "get_anthropic_compat",
    "get_beta_features",
    "get_cache_control",
    "insert_thinking_level_messages",
    "is_anthropic_effort",
    "is_anthropic_strict_unsupported_keyword",
    "is_o_auth_token",
    "map_stop_reason",
    "map_thinking_level_to_effort",
    "normalize_tool_call_id",
    "resolve_cache_retention",
    "should_use_fine_grained_tool_streaming_beta",
    "should_use_server_side_fallback_beta",
    "to_claude_code_name",
]


# ---------------------------------------------------------------------------
# SSE decoding
# ---------------------------------------------------------------------------


@dataclass
class ServerSentEvent:
    event: str | None
    data: str
    raw: list[str]


ANTHROPIC_MESSAGE_EVENTS = {
    "message_start",
    "message_delta",
    "message_stop",
    "content_block_start",
    "content_block_delta",
    "content_block_stop",
}


def flush_sse_event(state: dict[str, Any]) -> ServerSentEvent | None:
    if not state["event"] and not state["data"]:
        return None
    event = ServerSentEvent(
        event=state["event"],
        data="\n".join(state["data"]),
        raw=[*state["raw"]],
    )
    state["event"] = None
    state["data"] = []
    state["raw"] = []
    return event


def decode_sse_line(line: str, state: dict[str, Any]) -> ServerSentEvent | None:
    if line == "":
        return flush_sse_event(state)

    state["raw"].append(line)
    if line.startswith(":"):
        return None

    delimiter_index = line.find(":")
    field_name = line if delimiter_index == -1 else line[:delimiter_index]
    value = "" if delimiter_index == -1 else line[delimiter_index + 1 :]
    value = value.removeprefix(" ")

    if field_name == "event":
        state["event"] = value
    elif field_name == "data":
        state["data"].append(value)

    return None


async def iterate_sse_messages(
    lines: AsyncIterator[str], signal: Any = None
) -> AsyncIterator[ServerSentEvent]:
    """Decode raw response lines into server-sent events."""
    state: dict[str, Any] = {"event": None, "data": [], "raw": []}
    async for line in lines:
        if signal is not None and signal.aborted:
            raise RuntimeError("Request was aborted")
        event = decode_sse_line(line, state)
        if event is not None:
            yield event
    trailing_event = flush_sse_event(state)
    if trailing_event is not None:
        yield trailing_event


async def iterate_anthropic_events(
    lines: AsyncIterator[str], signal: Any = None
) -> AsyncIterator[dict[str, Any]]:
    """Yield parsed Anthropic message events; error events abort the stream."""
    saw_message_start = False
    saw_message_end = False

    async for sse in iterate_sse_messages(lines, signal):
        if sse.event == "error":
            raise RuntimeError(sse.data)

        if sse.event not in ANTHROPIC_MESSAGE_EVENTS:
            continue

        try:
            event = parse_json_with_repair(sse.data)
            if not isinstance(event, dict):
                raise TypeError("event is not an object")
        except Exception as error:
            raise RuntimeError(
                f"Could not parse Anthropic SSE event {sse.event}: {error}; "
                f"data={sse.data}; raw={'\\n'.join(sse.raw)}"
            ) from error
        if event.get("type") == "message_start":
            saw_message_start = True
        elif event.get("type") == "message_stop":
            saw_message_end = True
        yield event

    if saw_message_start and not saw_message_end:
        raise RuntimeError("Anthropic stream ended before message_stop")


# ---------------------------------------------------------------------------
# Message threads
# ---------------------------------------------------------------------------


class ThreadEntry(TypedDict):
    # Number of messages in the last full request as sent plus the converted reply.
    prefixCount: int
    # `hashThreadPrefix()` of the request's settings and those messages.
    prefixHash: str
    # Id of the reply to continue from.
    replyId: str


#: Per session: where the next request can continue, or "off" after the endpoint
#: rejected threads.
thread_state: dict[str, ThreadEntry | str] = {}
MAX_THREAD_STATE_ENTRIES = 10_000

#: Rejections of a `continue` that a new thread fixes: expired, raced, or a fixed
#: setting changed.
NEW_THREAD_ERRORS = {
    "thread_not_found",
    "thread_already_continued",
    "thread_continue_in_flight",
    "thread_fingerprint_mismatch",
}


def set_thread_state(session_id: str, value: ThreadEntry | str) -> None:
    """Set a session's thread state, keeping at most ``MAX_THREAD_STATE_ENTRIES``."""
    thread_state.pop(session_id, None)
    thread_state[session_id] = value
    if len(thread_state) > MAX_THREAD_STATE_ENTRIES:
        oldest = next(iter(thread_state), None)
        if oldest is not None:
            thread_state.pop(oldest, None)


def _cleanup_thread_state(session_id: str | None) -> None:
    if session_id:
        thread_state.pop(session_id, None)
    else:
        thread_state.clear()


register_session_resource_cleanup(_cleanup_thread_state)

_SKIP = object()


def _normalize_for_thread_hash(key: str | None, value: Any) -> Any:
    # Cache markers don't change what a message means, but they move between
    # requests, so they are excluded from the hash.
    if key == "cache_control":
        return _SKIP
    # The newest user message's string content is sent as one text block when it
    # carries a cache marker; the next request sends the same message as a string.
    if key == "content" and isinstance(value, str):
        return [{"type": "text", "text": value}]
    if isinstance(value, dict):
        return {
            child_key: normalized
            for child_key, child_value in value.items()
            if (normalized := _normalize_for_thread_hash(child_key, child_value))
            is not _SKIP
        }
    if isinstance(value, list):
        return [_normalize_for_thread_hash(None, item) for item in value]
    return value


def hash_thread_prefix(
    model: Model[Literal["anthropic-messages"]],
    params: dict[str, Any],
    messages: list[Any],
) -> str:
    """Hash of everything a `continue` builds on: fixed settings plus held messages."""
    settings = json.dumps(
        [
            model["provider"],
            model["baseUrl"],
            params.get("model"),
            params.get("system"),
            params.get("tools"),
            params.get("thinking"),
            params.get("output_config"),
            params.get("tool_choice"),
            params.get("betas"),
            params.get("fallbacks"),
        ],
        separators=(",", ":"),
    )
    conversation = json.dumps(
        _normalize_for_thread_hash(None, messages), separators=(",", ":"), default=str
    )
    return short_hash(settings + conversation)


@dataclass
class PreparedThreadRequest:
    session_id: str
    body: dict[str, Any]


def create_thread_request(
    session_id: str, params: dict[str, Any]
) -> PreparedThreadRequest:
    return PreparedThreadRequest(session_id, {**params, "thread": {"type": "create"}})


def prepare_thread_request(
    model: Model[Literal["anthropic-messages"]],
    session_id: str,
    params: dict[str, Any],
) -> PreparedThreadRequest | None:
    state = thread_state.get(session_id)
    if state == "off":
        return None
    messages = params.get("messages") or []
    if (
        isinstance(state, dict)
        and len(messages) > state["prefixCount"]
        and hash_thread_prefix(model, params, messages[: state["prefixCount"]])
        == state["prefixHash"]
    ):
        # Each reply can be continued once; deleting also keeps a concurrent
        # request from trying.
        thread_state.pop(session_id, None)
        rest = {
            key: value
            for key, value in params.items()
            if key not in ("system", "tools")
        }
        return PreparedThreadRequest(
            session_id,
            {
                **rest,
                "messages": messages[state["prefixCount"] :],
                "thread": {"type": "continue", "previous_message_id": state["replyId"]},
            },
        )
    return create_thread_request(session_id, params)


def get_thread_error_code(error: BaseException) -> str | None:
    """The ``error_code`` Anthropic puts in ``error.details`` of thread rejections."""
    body = getattr(error, "body", None)
    if not isinstance(body, str):
        return None
    try:
        parsed = json.loads(body)
    except ValueError:
        return None
    code = (
        parsed.get("error", {}).get("details", {}).get("error_code")
        if isinstance(parsed, dict)
        else None
    )
    return code if isinstance(code, str) else None


def _api_error_message(error: BaseException) -> str:
    body = getattr(error, "body", None)
    if isinstance(body, str):
        try:
            parsed = json.loads(body)
        except ValueError:
            return str(error)
        message = (
            parsed.get("error", {}).get("message") if isinstance(parsed, dict) else None
        )
        if isinstance(message, str):
            return message
    return str(error)


def _api_error_type(error: BaseException) -> str | None:
    body = getattr(error, "body", None)
    if isinstance(body, str):
        try:
            parsed = json.loads(body)
        except ValueError:
            return None
        type_ = (
            parsed.get("error", {}).get("type") if isinstance(parsed, dict) else None
        )
        return type_ if isinstance(type_, str) else None
    return None


async def send_thread_request(
    thread: PreparedThreadRequest,
    params: dict[str, Any],
    send: Any,
    output: dict[str, Any],
    signal: Any = None,
) -> dict[str, Any]:
    """Send a thread request, resending once when the rejection is about the thread."""
    try:
        return {"response": await send(thread.body), "thread": thread}
    except HttpStatusError as error:
        if signal is not None and signal.aborted:
            raise
        error_code = get_thread_error_code(error)
        start_new_thread = error_code is not None and error_code in NEW_THREAD_ERRORS
        # The endpoint can't use threads: it can't thread this request, or it
        # doesn't know the `thread` field and rejects it without a code.
        threads_unsupported = error_code == "thread_unsupported_request" or (
            error_code is None
            and error.status == 400
            and "thread" in _api_error_message(error)
        )
        if not start_new_thread and not threads_unsupported:
            raise
        # Recorded before the resend, so a failed resend keeps it.
        append_assistant_message_diagnostic(
            output,
            {
                "type": "anthropic_thread_fallback",
                "timestamp": int(time.time() * 1000),
                "error": {"message": _api_error_message(error)},
                "details": {"reason": error_code or str(error.status)},
            },
        )
        if start_new_thread:
            created = create_thread_request(thread.session_id, params)
            return {"response": await send(created.body), "thread": created}
        # With the threads beta, a request without `thread` is a normal request.
        response = await send(params)
        set_thread_state(thread.session_id, "off")
        return {"response": response, "thread": None}


def record_thread_reply(
    model: Model[Literal["anthropic-messages"]],
    thread: PreparedThreadRequest,
    params: dict[str, Any],
    output: dict[str, Any],
    is_o_auth: bool,
    allow_empty_signature: bool,
) -> None:
    """Record where the session's next request can continue."""
    # `responseModel` is set only when a fallback model answered; the server does
    # not store those replies, so they cannot be continued.
    if output.get("responseId") is None or output.get("responseModel") is not None:
        return
    # Convert the reply like the next request will, keeping only the assistant
    # message (transformMessages adds placeholder results for trailing tool calls).
    transformed = transform_messages(
        [cast("Any", output)],
        cast("Model[Any]", model),
        lambda id, _m, _s: normalize_tool_call_id(id),
    )
    reply = [
        message
        for message in convert_messages(
            transformed, is_o_auth, None, allow_empty_signature
        ).messages
        if message.get("role") == "assistant"
    ]
    prefix = [*(params.get("messages") or []), *reply]
    set_thread_state(
        thread.session_id,
        {
            "prefixCount": len(prefix),
            "prefixHash": hash_thread_prefix(model, params, prefix),
            "replyId": output["responseId"],
        },
    )


# ---------------------------------------------------------------------------
# Client and streaming
# ---------------------------------------------------------------------------


def has_request_auth(api_key: str | None, headers: ProviderHeaders | None) -> bool:
    return (
        bool(api_key)
        or has_header(headers, "authorization")
        or has_header(headers, "x-api-key")
        or has_header(headers, "cf-aig-authorization")
    )


def has_header(headers: ProviderHeaders | None, name: str) -> bool:
    if not headers:
        return False
    expected = name.lower()
    for key, value in headers.items():
        if key.lower() == expected and value is not None and value.strip():
            return True
    return False


def assert_request_auth(
    provider: str, api_key: str | None, headers: ProviderHeaders | None
) -> None:
    if not has_request_auth(api_key, headers):
        raise RuntimeError(f"No API key for provider: {provider}")


def get_anthropic_federation(
    model: Model[Literal["anthropic-messages"]],
    api_key: str | None,
    headers: ProviderHeaders | None,
    env: ProviderEnv | None = None,
) -> dict[str, Any] | None:
    """Workload identity federation configuration, as documented by Anthropic.

    There is no SDK here: the configuration is reported and the caller raises a
    clear error instead of silently falling back to unauthenticated requests.
    """
    if model["provider"] != "anthropic" or has_request_auth(api_key, headers):
        return None
    federation_rule_id = get_provider_env_value("ANTHROPIC_FEDERATION_RULE_ID", env)
    organization_id = get_provider_env_value("ANTHROPIC_ORGANIZATION_ID", env)
    identity_token_file = get_provider_env_value("ANTHROPIC_IDENTITY_TOKEN_FILE", env)
    if not federation_rule_id or not organization_id or not identity_token_file:
        return None
    return {
        "organization_id": organization_id,
        "workspace_id": get_provider_env_value("ANTHROPIC_WORKSPACE_ID", env),
        "authentication": {
            "type": "oidc_federation",
            "federation_rule_id": federation_rule_id,
            "service_account_id": get_provider_env_value(
                "ANTHROPIC_SERVICE_ACCOUNT_ID", env
            ),
            "identity_token": {"source": "file", "path": identity_token_file},
        },
    }


@dataclass
class AnthropicClientConfig:
    base_url: str
    headers: dict[str, str]
    is_o_auth_token: bool = False


def merge_headers(*header_sources: Mapping[str, str | None] | None) -> dict[str, str]:
    merged: dict[str, str | None] = {}
    for headers in header_sources:
        if headers:
            merged.update(headers)
    return {key: value for key, value in merged.items() if value is not None}


def create_client(
    model: Model[Literal["anthropic-messages"]],
    api_key: str | None,
    options_headers: ProviderHeaders | None = None,
    dynamic_headers: dict[str, str] | None = None,
    session_id: str | None = None,
    identity: ClientIdentity | None = None,
) -> AnthropicClientConfig:
    """Header/auth configuration replacing the Anthropic SDK client."""
    # Copilot: Bearer auth.
    if model["provider"] == "github-copilot":
        return AnthropicClientConfig(
            model["baseUrl"],
            merge_headers(
                get_identity_headers(model, identity),
                {
                    "accept": "application/json",
                    "anthropic-dangerous-direct-browser-access": "true",
                },
                model.get("headers"),
                dynamic_headers,
                options_headers,
            ),
            False,
        )

    # OAuth: Bearer auth, Claude Code identity headers instead of the client identity.
    if api_key and is_o_auth_token(api_key):
        return AnthropicClientConfig(
            model["baseUrl"],
            merge_headers(
                {
                    "accept": "application/json",
                    "anthropic-dangerous-direct-browser-access": "true",
                    "user-agent": f"claude-cli/{claude_code_version}",
                    "x-app": "cli",
                },
                model.get("headers"),
                options_headers,
            ),
            True,
        )

    # API key or header-owned auth.
    compat = get_anthropic_compat(model)
    session_affinity_headers: dict[str, str] = {}
    if session_id and compat["sendSessionAffinityHeaders"]:
        header = (
            "x-session-id"
            if compat.get("sessionAffinityFormat") == "openrouter"
            else "x-session-affinity"
        )
        session_affinity_headers[header] = session_id
    return AnthropicClientConfig(
        model["baseUrl"],
        merge_headers(
            get_identity_headers(model, identity),
            {
                "accept": "application/json",
                "anthropic-dangerous-direct-browser-access": "true",
            },
            session_affinity_headers,
            model.get("headers"),
            options_headers,
        ),
        False,
    )


def _create_output(model: Model[Literal["anthropic-messages"]]) -> dict[str, Any]:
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
    if hasattr(value, "__await__"):
        return await value
    return value


def stream(
    model: Model[Literal["anthropic-messages"]],
    context: TranscriptContext,
    options: AnthropicOptions | None = None,
) -> AssistantMessageEventStream:
    """Stream a Claude message through the Anthropic Messages API."""
    options = options or {}
    event_stream = AssistantMessageEventStream()
    compat = get_anthropic_compat(model)
    normalized_context = resolve_transcript(
        context, compat["supportsMidConvoSystemMessages"]
    )
    current_tools = get_current_tools(normalized_context["messages"])

    async def run() -> None:
        output = _create_output(model)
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

            retry_options: ProviderRetryOptions = {}
            if (max_retries_value := options.get("maxRetries")) is not None:
                retry_options["maxRetries"] = max_retries_value
            if (max_retry_delay_ms_value := options.get("maxRetryDelayMs")) is not None:
                retry_options["maxRetryDelayMs"] = max_retry_delay_ms_value
            if (signal_value := options.get("signal")) is not None:
                retry_options["signal"] = signal_value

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

            # Stream state per Anthropic block index, kept off the content blocks so
            # it never reaches partials.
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
                    compat_raw: dict[str, Any] = cast(
                        "dict[str, Any]", model.get("compat") or {}
                    )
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
                    # Anthropic doesn't provide total_tokens, compute from components.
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
                    # Only update usage fields if present (not null). Preserves
                    # input_tokens from message_start when proxies omit it.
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
                    # Anthropic doesn't provide total_tokens, compute from components.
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
        except Exception as error:  # noqa: BLE001 - encoded in the stream, like the TS version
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
    """Stream with a seed thinking level mapped to Anthropic thinking options."""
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

    compat_raw: dict[str, Any] = cast("dict[str, Any]", model.get("compat") or {})
    # For models with adaptive thinking: use an effort level. For older models:
    # use budget-based thinking.
    if compat_raw.get("forceAdaptiveThinking") is True:
        base["thinkingEnabled"] = True
        base["effort"] = map_thinking_level_to_effort(model, reasoning_value)
        return stream(model, context, base)

    # None means the caller did not request an output cap; let the helper use the
    # model cap. Do not coerce to 0, or the thinking budget would become the
    # entire max_tokens value.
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

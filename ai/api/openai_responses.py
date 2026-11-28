"""OpenAI Responses adapter: ChatGPT sign-in awareness, prompt-cache fields,
``configuration_update`` items for mid-conversation effort, service-tier
pricing, and the shared Responses stream normalizer.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Literal, TypedDict, cast

from ..model.models_thinking import clamp_thinking_level
from ..providers.model_schema import CacheRetention
from ..types import (
    Api,
    AssistantMessage,
    Model,
    ProviderHeaders,
    SimpleStreamOptions,
    StreamOptions,
    TranscriptContext,
    Usage,
)
from ..utils.error_body import format_provider_error, normalize_provider_error
from ..utils.event_stream import AssistantMessageEventStream
from ..utils.identity import ClientIdentity, get_identity_headers
from ..utils.provider_retry import ProviderRetryOptions
from ..utils.transcript import (
    get_declared_tools,
    resolve_transcript,
    resolve_transcript_tools,
)
from .core.constrained_sampling import create_grammar_tool_input_properties
from .core.simple_options import build_base_options, resolve_sampling_params
from .core.transport import open_sse_stream
from .github_copilot_headers import (
    build_copilot_dynamic_headers,
    has_copilot_vision_input,
)
from .openai_compat import resolve_cache_retention
from .openai_prompt_cache import clamp_open_ai_prompt_cache_key
from .openai_responses_shared import (
    ConvertResponsesMessagesOptions,
    OpenAIResponsesStreamOptions,
    convert_responses_messages,
    convert_responses_tools,
    get_responses_tool_support,
    process_responses_stream,
)

OPENAI_TOOL_CALL_PROVIDERS = {"openai", "openai-codex", "opencode"}
# OpenAI Responses rejects max_output_tokens below 16.
OPENAI_RESPONSES_MIN_OUTPUT_TOKENS = 16
CHATGPT_USAGE_URL = "https://chatgpt.com/settings/usage"
CHATGPT_WORKSPACE_LIMIT_HINT = (
    "You've reached your ChatGPT workspace's usage limit. Ask your workspace admin to increase it "
    "at admin.openai.com → Workspace → Usage limits."
)
# Fixed reasoning.effort while configuration_update items carry the thinking level.
CONFIGURATION_UPDATE_REQUEST_EFFORT = "medium"


class OpenAIResponsesCompatResolved(TypedDict):
    supportsDeveloperRole: bool
    supportsMidConvoSystemMessages: bool
    sessionAffinityFormat: Literal["openai", "openai-nosession", "openrouter"]
    promptCacheKeyMode: Literal["auto", "enabled", "disabled"]
    supportsLongCacheRetention: bool
    supportsStrictMode: bool
    supportsOpenAIGrammarTools: bool
    supportsAdditionalTools: bool
    supportsToolSearch: bool
    supportsExplicitPromptCacheMode: bool
    supportsMaxOutputTokens: bool
    supportsMidConvoEffort: bool


class OpenAIResponsesOptions(StreamOptions, total=False):
    reasoningEffort: Literal["minimal", "low", "medium", "high", "xhigh", "max"]
    reasoningSummary: Literal["auto", "detailed", "concise"] | None
    serviceTier: Literal["auto", "default", "flex", "priority", "fast"]
    toolChoice: str | dict[str, Any]


@dataclass
class ResponsesClientConfig:
    """What ``createClient()`` hands the transport (replaces the OpenAI SDK client)."""

    api_key: str
    base_url: str
    default_headers: dict[str, str]


def is_chat_gpt_sign_in(
    model: Model[Literal["openai-responses"]], api_key: str | None
) -> bool:
    """A non-``sk-`` credential sent directly to OpenAI is a Sign in with ChatGPT token."""
    return (
        model["provider"] == "openai"
        and model["baseUrl"] == "https://api.openai.com/v1"
        and api_key is not None
        and not api_key.startswith("sk-")
    )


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


def detect_session_affinity_format(
    model: Model[Literal["openai-responses"]],
) -> Literal["openai", "openrouter"]:
    return (
        "openrouter"
        if model["provider"] == "openrouter" or "openrouter.ai" in model["baseUrl"]
        else "openai"
    )


def get_compat(
    model: Model[Literal["openai-responses"]],
) -> OpenAIResponsesCompatResolved:
    compat: dict[str, Any] = cast("dict[str, Any]", model.get("compat") or {})
    resolved: OpenAIResponsesCompatResolved = {
        "supportsDeveloperRole": compat.get("supportsDeveloperRole", True),
        "supportsMidConvoSystemMessages": compat.get(
            "supportsMidConvoSystemMessages", False
        ),
        "sessionAffinityFormat": compat.get("sessionAffinityFormat")
        or detect_session_affinity_format(model),
        "promptCacheKeyMode": compat.get("promptCacheKeyMode") or "auto",
        "supportsLongCacheRetention": compat.get("supportsLongCacheRetention", True),
        "supportsStrictMode": compat.get("supportsStrictMode", False),
        "supportsOpenAIGrammarTools": compat.get("supportsOpenAIGrammarTools", False),
        "supportsAdditionalTools": compat.get("supportsAdditionalTools", False),
        "supportsToolSearch": compat.get("supportsToolSearch", False),
        "supportsExplicitPromptCacheMode": compat.get(
            "supportsExplicitPromptCacheMode", False
        ),
        "supportsMaxOutputTokens": compat.get("supportsMaxOutputTokens", True),
        "supportsMidConvoEffort": compat.get("supportsMidConvoEffort", False),
    }
    return resolved


def get_configuration_update_effort(
    model: Model[Literal["openai-responses"]],
    options: OpenAIResponsesOptions | None,
    compat: OpenAIResponsesCompatResolved,
) -> str | None:
    """Effort to send in configuration_update items, or None to send reasoning.effort."""
    reasoning_effort = (options or {}).get("reasoningEffort")
    if (
        not compat["supportsMidConvoEffort"]
        or not reasoning_effort
        # Sign in with ChatGPT rejects configuration_update items.
        or is_chat_gpt_sign_in(model, (options or {}).get("apiKey"))
    ):
        return None
    return (model.get("thinkingLevelMap") or {}).get(
        reasoning_effort
    ) or reasoning_effort


def get_prompt_cache_retention(
    compat: OpenAIResponsesCompatResolved, cache_retention: CacheRetention
) -> Literal["24h"] | None:
    return (
        "24h"
        if cache_retention == "long"
        and compat["supportsLongCacheRetention"]
        and not compat["supportsExplicitPromptCacheMode"]
        else None
    )


def get_prompt_cache_options(
    compat: OpenAIResponsesCompatResolved, cache_retention: CacheRetention
) -> dict[str, Any] | None:
    if not compat["supportsExplicitPromptCacheMode"]:
        return None
    if cache_retention == "none":
        return {"mode": "explicit"}
    if cache_retention == "long" and compat["supportsLongCacheRetention"]:
        return {"ttl": "30m"}
    return None


def create_client(
    model: Model[Literal["openai-responses"]],
    context: TranscriptContext,
    api_key: str,
    options_headers: ProviderHeaders | None = None,
    identity: ClientIdentity | None = None,
    session_id: str | None = None,
) -> ResponsesClientConfig:
    compat = get_compat(model)
    headers: dict[str, str | None] = {
        **get_identity_headers(model, identity),
        **(model.get("headers") or {}),
    }
    if model["provider"] == "github-copilot":
        headers.update(
            build_copilot_dynamic_headers(
                {
                    "messages": context["messages"],
                    "hasImages": has_copilot_vision_input(context["messages"]),
                }
            )
        )

    if session_id:
        if compat["sessionAffinityFormat"] == "openrouter":
            headers["x-session-id"] = session_id
        else:
            if compat["sessionAffinityFormat"] == "openai":
                headers["session-id"] = session_id
            headers["x-client-request-id"] = session_id

    # Merge options headers last so they can override defaults.
    if options_headers:
        headers.update(options_headers)

    return ResponsesClientConfig(
        api_key=api_key,
        base_url=model["baseUrl"],
        default_headers={
            key: value for key, value in headers.items() if value is not None
        },
    )


def build_params(
    model: Model[Literal["openai-responses"]],
    context: TranscriptContext,
    options: OpenAIResponsesOptions | None,
    compat: OpenAIResponsesCompatResolved,
    grammar_tool_input_properties: dict[str, str],
    configuration_update_effort: str | None,
) -> dict[str, Any]:
    options = options or {}
    transcript_tools = resolve_transcript_tools(
        context["messages"], get_responses_tool_support(dict(compat))
    )
    messages = convert_responses_messages(
        cast("Model[Any]", model),
        context,
        OPENAI_TOOL_CALL_PROVIDERS,
        cast(
            "ConvertResponsesMessagesOptions",
            {
                "grammarToolInputProperties": grammar_tool_input_properties,
                "supportsMidConvoSystemMessages": compat[
                    "supportsMidConvoSystemMessages"
                ],
                "supportsAdditionalTools": compat["supportsAdditionalTools"],
                "supportsToolSearch": compat["supportsToolSearch"],
                "toolOptions": {
                    "supportsStrictMode": compat["supportsStrictMode"],
                    "supportsOpenAIGrammarTools": compat["supportsOpenAIGrammarTools"],
                },
                **(
                    {"configurationUpdateEffort": configuration_update_effort}
                    if configuration_update_effort is not None
                    else {}
                ),
            },
        ),
    )

    cache_retention = resolve_cache_retention(
        options.get("cacheRetention"), options.get("env")
    )
    send_prompt_cache_key = (
        cache_retention != "none" and compat["promptCacheKeyMode"] != "disabled"
    )
    # Sign in with ChatGPT rejects these request fields.
    omit_unsupported_fields = is_chat_gpt_sign_in(model, options.get("apiKey"))

    params: dict[str, Any] = {
        "model": model["id"],
        "input": messages,
        "stream": True,
        "store": False,
    }
    if send_prompt_cache_key:
        params["prompt_cache_key"] = clamp_open_ai_prompt_cache_key(
            options.get("sessionId")
        )
    if not omit_unsupported_fields:
        retention = get_prompt_cache_retention(compat, cache_retention)
        if retention:
            params["prompt_cache_retention"] = retention
        cache_options = get_prompt_cache_options(compat, cache_retention)
        if cache_options:
            params["prompt_cache_options"] = cache_options

    if (
        (max_tokens_value := options.get("maxTokens"))
        and compat["supportsMaxOutputTokens"]
        and not omit_unsupported_fields
    ):
        params["max_output_tokens"] = max(
            max_tokens_value, OPENAI_RESPONSES_MIN_OUTPUT_TOKENS
        )

    if (
        temperature_value := options.get("temperature")
    ) is not None and not omit_unsupported_fields:
        params["temperature"] = temperature_value

    if (service_tier_value := options.get("serviceTier")) is not None:
        params["service_tier"] = service_tier_value

    if transcript_tools["requestTools"]:
        params["tools"] = convert_responses_tools(
            transcript_tools["requestTools"],
            {
                "supportsStrictMode": compat["supportsStrictMode"],
                "supportsOpenAIGrammarTools": compat["supportsOpenAIGrammarTools"],
            },
        )

    if (tool_choice_value := options.get("toolChoice")) is not None:
        params["tool_choice"] = tool_choice_value

    reasoning_effort = options.get("reasoningEffort") or (
        "medium" if options.get("reasoningSummary") else None
    )
    if model.get("reasoning"):
        level_map = model.get("thinkingLevelMap") or {}
        if reasoning_effort:
            requested_effort = level_map.get(reasoning_effort) or reasoning_effort
            effort = (
                requested_effort
                if configuration_update_effort is None
                else CONFIGURATION_UPDATE_REQUEST_EFFORT
            )
            params["reasoning"] = {
                "effort": effort,
                "summary": options.get("reasoningSummary") or "auto",
            }
            params["include"] = ["reasoning.encrypted_content"]
        elif model["provider"] != "github-copilot" and (
            "off" not in level_map or level_map["off"] is not None
        ):
            params["reasoning"] = {"effort": level_map.get("off") or "none"}
        if model["provider"] == "xai":
            params["include"] = ["reasoning.encrypted_content"]

    # Last, so model and request sampling parameters override named request fields.
    sampling_params = resolve_sampling_params(
        model, reasoning_effort or "off", options.get("samplingParams")
    )
    if sampling_params:
        params.update(sampling_params)

    return params


def get_service_tier_cost_multiplier(
    model: Model[Literal["openai-responses"]], service_tier: str | None
) -> float:
    if service_tier == "flex":
        return 0.5
    if service_tier in ("priority", "fast"):
        return 2.5 if model["id"] == "gpt-5.5" else 2
    return 1


def apply_service_tier_pricing(
    usage: Usage, service_tier: str | None, model: Model[Literal["openai-responses"]]
) -> None:
    multiplier = get_service_tier_cost_multiplier(model, service_tier)
    if multiplier == 1:
        return
    cost = usage["cost"]
    cost["input"] *= multiplier
    cost["output"] *= multiplier
    cost["cacheRead"] *= multiplier
    cost["cacheWrite"] *= multiplier
    cost["total"] = (
        cost["input"] + cost["output"] + cost["cacheRead"] + cost["cacheWrite"]
    )


def _create_output(
    model: Model[Literal["openai-responses"]], provider_thinking_level: str | None
) -> AssistantMessage:
    output: AssistantMessage = {
        "role": "assistant",
        "content": [],
        "api": cast("Api", model["api"]),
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
    if provider_thinking_level is not None:
        output["providerThinkingLevel"] = provider_thinking_level
    return output


async def _maybe_await(value: Any) -> Any:
    if hasattr(value, "__await__"):
        return await value
    return value


def stream(
    model: Model[Literal["openai-responses"]],
    context: TranscriptContext,
    options: OpenAIResponsesOptions | None = None,
) -> AssistantMessageEventStream:
    """Generate a response with the OpenAI Responses API."""
    options = options or {}
    event_stream = AssistantMessageEventStream()
    compat = get_compat(model)
    normalized_context = resolve_transcript(
        context, compat["supportsMidConvoSystemMessages"]
    )
    configuration_update_effort = get_configuration_update_effort(
        model, options, compat
    )

    async def run() -> None:
        output = _create_output(model, configuration_update_effort)
        try:
            api_key = get_client_api_key(
                model["provider"], options.get("apiKey"), options.get("headers")
            )
            cache_retention = resolve_cache_retention(
                options.get("cacheRetention"), options.get("env")
            )
            cache_session_id = (
                options.get("sessionId") if cache_retention != "none" else None
            )
            grammar_tool_input_properties = create_grammar_tool_input_properties(
                get_declared_tools(normalized_context["messages"]),
                compat["supportsOpenAIGrammarTools"],
            )
            client = create_client(
                model,
                normalized_context,
                api_key,
                options.get("headers"),
                options.get("identity"),
                cache_session_id,
            )
            params = build_params(
                model,
                normalized_context,
                options,
                compat,
                grammar_tool_input_properties,
                configuration_update_effort,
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

            url = client.base_url.rstrip("/") + "/responses"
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

            async def events() -> AsyncIterator[Any]:
                async for sse_event in opened_stream:
                    data = sse_event.data
                    if not data or data.strip() == "[DONE]":
                        continue
                    try:
                        yield json.loads(data)
                    except ValueError:
                        continue

            await process_responses_stream(
                events(),
                output,
                event_stream,
                cast("Model[Any]", model),
                cast(
                    "OpenAIResponsesStreamOptions",
                    {
                        "grammarToolInputProperties": grammar_tool_input_properties,
                        "applyServiceTierPricing": lambda usage, service_tier: (
                            apply_service_tier_pricing(usage, service_tier, model)
                        ),
                        **(
                            {"onProviderStreamEvent": on_provider_stream_event}
                            if (
                                on_provider_stream_event := options.get(
                                    "onProviderStreamEvent"
                                )
                            )
                            is not None
                            else {}
                        ),
                        **(
                            {"serviceTier": service_tier_value}
                            if (service_tier_value := options.get("serviceTier"))
                            is not None
                            else {}
                        ),
                    },
                ),
            )

            signal = options.get("signal")
            if signal is not None and signal.aborted:
                raise RuntimeError("Request was aborted")
            if output["stopReason"] == "pending":
                raise RuntimeError(
                    "OpenAI Responses stream ended without a stop reason"
                )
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
        except Exception as error:  # noqa: BLE001 - encoded in the stream, like the TS version
            signal = options.get("signal")
            output["stopReason"] = (
                "aborted" if signal is not None and signal.aborted else "error"
            )
            error_message = format_provider_error(
                normalize_provider_error(error),
                f"{'OpenAI' if model['provider'] == 'openai' else model['provider']} API error",
            )
            # Sign in with ChatGPT shares the subscription's usage limit with other apps.
            if "subscription_sharing_usage_limit_exceeded" in error_message:
                output["errorMessage"] = (
                    f"{error_message}\nCheck your ChatGPT usage: {CHATGPT_USAGE_URL}"
                )
            elif (
                "subscription_sharing_workplace_individual_usage_limit_exceeded"
                in error_message
            ):
                output["errorMessage"] = (
                    f"{error_message}\n{CHATGPT_WORKSPACE_LIMIT_HINT}"
                )
            else:
                output["errorMessage"] = error_message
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
    model: Model[Literal["openai-responses"]],
    context: TranscriptContext,
    options: SimpleStreamOptions | None = None,
) -> AssistantMessageEventStream:
    options = options or {}
    get_client_api_key(model["provider"], options.get("apiKey"), options.get("headers"))

    base = cast(
        "OpenAIResponsesOptions",
        {
            **build_base_options(model, context, options, options.get("apiKey")),
            "toolChoice": options.get("toolChoice"),
        },
    )
    reasoning_value = options.get("reasoning")
    clamped_reasoning = (
        clamp_thinking_level(model, reasoning_value) if reasoning_value else None
    )
    if clamped_reasoning is not None and clamped_reasoning != "off":
        base["reasoningEffort"] = clamped_reasoning
    return stream(model, context, base)


__all__ = [
    "CHATGPT_USAGE_URL",
    "CHATGPT_WORKSPACE_LIMIT_HINT",
    "CONFIGURATION_UPDATE_REQUEST_EFFORT",
    "OPENAI_RESPONSES_MIN_OUTPUT_TOKENS",
    "OPENAI_TOOL_CALL_PROVIDERS",
    "OpenAIResponsesCompatResolved",
    "OpenAIResponsesOptions",
    "ResponsesClientConfig",
    "apply_service_tier_pricing",
    "build_params",
    "create_client",
    "detect_session_affinity_format",
    "get_client_api_key",
    "get_compat",
    "get_configuration_update_effort",
    "get_prompt_cache_options",
    "get_prompt_cache_retention",
    "get_service_tier_cost_multiplier",
    "has_header",
    "is_chat_gpt_sign_in",
    "resolve_cache_retention",
    "stream",
    "stream_simple",
]

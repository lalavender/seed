"""Azure OpenAI Responses adapter. Reuses the shared Responses conversion and
stream normalizer; Azure-specific bits are endpoint/deployment resolution and
error formatting.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Literal, cast

from ..model.models_thinking import clamp_thinking_level
from ..types import (
    AssistantMessage,
    Model,
    SimpleStreamOptions,
    TranscriptContext,
)
from ..utils.error_body import format_provider_error, normalize_provider_error
from ..utils.event_stream import AssistantMessageEventStream
from ..utils.identity import get_identity_headers
from ..utils.provider_retry import ProviderRetryOptions
from ..utils.transcript import (
    get_declared_tools,
    resolve_transcript,
    resolve_transcript_tools,
)
from .azure_openai_config import (
    AzureEndpointOptions,
    resolve_azure_config,
    resolve_deployment_name,
)
from .core.constrained_sampling import create_grammar_tool_input_properties
from .core.simple_options import build_base_options, resolve_sampling_params
from .core.transport import open_sse_stream
from .openai_prompt_cache import clamp_open_ai_prompt_cache_key
from .openai_responses_shared import (
    OpenAIResponsesStreamOptions,
    convert_responses_messages,
    convert_responses_tools,
    get_responses_tool_support,
    process_responses_stream,
)

AZURE_TOOL_CALL_PROVIDERS = {"openai", "openai-codex", "opencode", "azure"}
# OpenAI Responses rejects max_output_tokens below 16.
OPENAI_RESPONSES_MIN_OUTPUT_TOKENS = 16


class AzureOpenAIResponsesOptions(AzureEndpointOptions, total=False):
    reasoningEffort: Literal["minimal", "low", "medium", "high", "xhigh", "max"]
    toolChoice: str | dict[str, Any]
    reasoningSummary: Literal["auto", "detailed", "concise"] | None


@dataclass
class AzureClientConfig:
    api_key: str
    base_url: str
    api_version: str
    default_headers: dict[str, str]


def format_azure_open_ai_error(error: BaseException) -> str:
    return format_provider_error(
        normalize_provider_error(error), "Azure OpenAI API error"
    )


def create_client(
    model: Model[Literal["azure-openai-responses"]],
    api_key: str,
    options: AzureOpenAIResponsesOptions | None = None,
) -> AzureClientConfig:
    options = options or {}
    headers: dict[str, str | None] = {
        **get_identity_headers(model, options.get("identity")),
        **(model.get("headers") or {}),
    }
    if headers_value := options.get("headers"):
        headers.update(headers_value)

    config = resolve_azure_config(cast("dict[str, str]", model), options)
    return AzureClientConfig(
        api_key=api_key,
        base_url=config["baseUrl"],
        api_version=config["apiVersion"],
        default_headers={
            key: value for key, value in headers.items() if value is not None
        },
    )


def build_params(
    model: Model[Literal["azure-openai-responses"]],
    context: TranscriptContext,
    options: AzureOpenAIResponsesOptions | None,
    deployment_name: str,
    grammar_tool_input_properties: dict[str, str] | None = None,
) -> dict[str, Any]:
    options = options or {}
    compat: dict[str, Any] = cast("dict[str, Any]", model.get("compat") or {})
    grammar_props = (
        grammar_tool_input_properties
        if grammar_tool_input_properties is not None
        else create_grammar_tool_input_properties(
            get_declared_tools(context["messages"]),
            compat.get("supportsOpenAIGrammarTools", False),
        )
    )
    supports_additional_tools = compat.get("supportsAdditionalTools", False)
    supports_tool_search = compat.get("supportsToolSearch", False)
    supports_mid_convo_system_messages = compat.get(
        "supportsMidConvoSystemMessages", False
    )

    transcript_tools = resolve_transcript_tools(
        context["messages"],
        get_responses_tool_support(
            {
                "supportsMidConvoSystemMessages": supports_mid_convo_system_messages,
                "supportsAdditionalTools": supports_additional_tools,
                "supportsToolSearch": supports_tool_search,
            }
        ),
    )
    messages = convert_responses_messages(
        cast("Model[Any]", model),
        context,
        AZURE_TOOL_CALL_PROVIDERS,
        {
            "grammarToolInputProperties": grammar_props,
            "supportsMidConvoSystemMessages": supports_mid_convo_system_messages,
            "supportsAdditionalTools": supports_additional_tools,
            "supportsToolSearch": supports_tool_search,
            "toolOptions": {
                "supportsStrictMode": compat.get("supportsStrictMode", True),
                "supportsOpenAIGrammarTools": compat.get(
                    "supportsOpenAIGrammarTools", False
                ),
            },
        },
    )

    params: dict[str, Any] = {
        "model": deployment_name,
        "input": messages,
        "stream": True,
        "store": False,
    }
    if compat.get("promptCacheKeyMode") != "disabled":
        params["prompt_cache_key"] = clamp_open_ai_prompt_cache_key(
            options.get("sessionId")
        )

    max_tokens_value = options.get("maxTokens")
    if max_tokens_value:
        params["max_output_tokens"] = max(
            max_tokens_value, OPENAI_RESPONSES_MIN_OUTPUT_TOKENS
        )

    if (temperature_value := options.get("temperature")) is not None:
        params["temperature"] = temperature_value

    if transcript_tools["requestTools"]:
        params["tools"] = convert_responses_tools(
            transcript_tools["requestTools"],
            {
                "supportsStrictMode": compat.get("supportsStrictMode", True),
                "supportsOpenAIGrammarTools": compat.get(
                    "supportsOpenAIGrammarTools", False
                ),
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
            effort = level_map.get(reasoning_effort) or reasoning_effort
            params["reasoning"] = {
                "effort": effort,
                "summary": options.get("reasoningSummary") or "auto",
            }
            params["include"] = ["reasoning.encrypted_content"]
        elif "off" not in level_map or level_map["off"] is not None:
            params["reasoning"] = {"effort": level_map.get("off") or "none"}

    # Last, so model and request sampling parameters override named request fields.
    sampling_params = resolve_sampling_params(
        model, reasoning_effort or "off", options.get("samplingParams")
    )
    if sampling_params:
        params.update(sampling_params)

    return params


def _create_output(model: Model[Literal["azure-openai-responses"]]) -> AssistantMessage:
    return {
        "role": "assistant",
        "content": [],
        "api": "azure-openai-responses",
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
    model: Model[Literal["azure-openai-responses"]],
    context: TranscriptContext,
    options: AzureOpenAIResponsesOptions | None = None,
) -> AssistantMessageEventStream:
    """Generate a response with the Azure OpenAI Responses API."""
    options = options or {}
    event_stream = AssistantMessageEventStream()
    normalized_context = resolve_transcript(
        context, (model.get("compat") or {}).get("supportsMidConvoSystemMessages")
    )

    async def run() -> None:
        deployment_name = resolve_deployment_name(
            cast("dict[str, str]", model), options
        )
        output = _create_output(model)
        try:
            api_key = options.get("apiKey")
            if not api_key:
                raise RuntimeError(f"No API key for provider: {model['provider']}")
            client = create_client(model, api_key, options)
            compat: dict[str, Any] = cast("dict[str, Any]", model.get("compat") or {})
            grammar_tool_input_properties = create_grammar_tool_input_properties(
                get_declared_tools(normalized_context["messages"]),
                compat.get("supportsOpenAIGrammarTools", False),
            )
            params = build_params(
                model,
                normalized_context,
                options,
                deployment_name,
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

            url = f"{client.base_url}/responses?api-version={client.api_version}"
            headers = {**client.default_headers, "api-key": client.api_key}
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
                    },
                ),
            )

            signal = options.get("signal")
            if signal is not None and signal.aborted:
                raise RuntimeError("Request was aborted")
            if output["stopReason"] == "pending":
                raise RuntimeError(
                    "Azure OpenAI Responses stream ended without a stop reason"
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
            output["errorMessage"] = format_azure_open_ai_error(error)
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
    model: Model[Literal["azure-openai-responses"]],
    context: TranscriptContext,
    options: SimpleStreamOptions | None = None,
) -> AssistantMessageEventStream:
    options = options or {}
    api_key = options.get("apiKey")
    if not api_key:
        raise RuntimeError(f"No API key for provider: {model['provider']}")

    base = cast(
        "AzureOpenAIResponsesOptions",
        {
            **build_base_options(model, context, options, api_key),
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
    "AZURE_TOOL_CALL_PROVIDERS",
    "OPENAI_RESPONSES_MIN_OUTPUT_TOKENS",
    "AzureClientConfig",
    "AzureOpenAIResponsesOptions",
    "build_params",
    "create_client",
    "format_azure_open_ai_error",
    "stream",
    "stream_simple",
]

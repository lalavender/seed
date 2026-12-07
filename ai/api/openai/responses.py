"""OpenAI Responses 适配器：ChatGPT 登录感知、prompt-cache 字段、用于会话中途 effort 的 ``configuration_update`` 项、service-tier 定价，以及共享的 Responses 流归一化."""

from dataclasses import dataclass
from typing import Any, Literal, TypedDict, cast

from ...model.thinking import clamp_thinking_level
from ...types import (
    AssistantMessage,
    CacheRetention,
    Model,
    ProviderHeaders,
    SimpleStreamOptions,
    StreamOptions,
    TranscriptContext,
    Usage,
)
from ...utils.http import format_provider_error, normalize_provider_error
from ...utils.identity import ClientIdentity, get_identity_headers
from ...utils.streaming import AssistantMessageEventStream
from ...utils.text import (
    get_declared_tools,
    resolve_transcript,
    resolve_transcript_tools,
)
from ..constrained_sampling import create_grammar_tool_input_properties
from ..simple_options import build_base_options, resolve_sampling_params
from .compat import get_client_api_key, resolve_cache_retention
from .github_copilot_headers import (
    build_copilot_dynamic_headers,
    has_copilot_vision_input,
)
from .prompt_cache import clamp_open_ai_prompt_cache_key
from .responses_shared import (
    OpenAIResponsesStreamOptions,
    ResponsesRequest,
    ResponsesStreamProtocol,
    convert_responses_messages,
    convert_responses_tools,
    get_responses_tool_support,
    stream_responses,
)

OPENAI_TOOL_CALL_PROVIDERS = {"openai", "openai-codex", "opencode"}
# OpenAI Responses 拒绝低于 16 的 max_output_tokens。
OPENAI_RESPONSES_MIN_OUTPUT_TOKENS = 16
CHATGPT_USAGE_URL = "https://chatgpt.com/settings/usage"
CHATGPT_WORKSPACE_LIMIT_HINT = (
    "You've reached your ChatGPT workspace's usage limit. Ask your workspace admin to increase it "
    "at admin.openai.com → Workspace → Usage limits."
)
# 固定 reasoning.effort，同时由 configuration_update 项携带 thinking 级别。
CONFIGURATION_UPDATE_REQUEST_EFFORT = "medium"


class OpenAIResponsesCompatResolved(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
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


class OpenAIResponsesOptions(StreamOptions, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    reasoningEffort: Literal["minimal", "low", "medium", "high", "xhigh", "max"]
    reasoningSummary: Literal["auto", "detailed", "concise"] | None
    serviceTier: Literal["auto", "default", "flex", "priority", "fast"]
    toolChoice: str | dict[str, Any]


@dataclass
class ResponsesClientConfig:
    """``createClient()`` 交给传输层的配置（替代 OpenAI SDK 客户端）."""

    api_key: str
    base_url: str
    default_headers: dict[str, str]


def is_chat_gpt_sign_in(
    model: Model[Literal["openai-responses"]], api_key: str | None
) -> bool:
    """直接发送给 OpenAI 的非 ``sk-`` 凭据是 Sign in with ChatGPT token."""
    return (
        model["provider"] == "openai"
        and model["baseUrl"] == "https://api.openai.com/v1"
        and api_key is not None
        and not api_key.startswith("sk-")
    )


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
    compat: dict[str, Any] = model.get("compat") or {}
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
    """要在 configuration_update 项中发送的 effort；为 None 时改为发送 reasoning.effort."""
    reasoning_effort = (options or {}).get("reasoningEffort")
    if (
        not compat["supportsMidConvoEffort"]
        or not reasoning_effort
        # Sign in with ChatGPT 拒绝 configuration_update 项。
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

    # 最后合并 options 的请求头，使它们可以覆盖默认值。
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
        {
            "grammarToolInputProperties": grammar_tool_input_properties,
            "supportsMidConvoSystemMessages": compat["supportsMidConvoSystemMessages"],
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
    )

    cache_retention = resolve_cache_retention(
        options.get("cacheRetention"), options.get("env")
    )
    send_prompt_cache_key = (
        cache_retention != "none" and compat["promptCacheKeyMode"] != "disabled"
    )
    # Sign in with ChatGPT 拒绝这些请求字段。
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

    # 放在最后，使模型和请求采样参数覆盖命名的请求字段。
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


def _format_responses_error(model: Model[Any], error: BaseException) -> str:
    message = format_provider_error(
        normalize_provider_error(error),
        f"{'OpenAI' if model['provider'] == 'openai' else model['provider']} API error",
    )
    # Sign in with ChatGPT 与其他应用共享订阅的用量限制。
    if "subscription_sharing_usage_limit_exceeded" in message:
        return f"{message}\nCheck your ChatGPT usage: {CHATGPT_USAGE_URL}"
    if "subscription_sharing_workplace_individual_usage_limit_exceeded" in message:
        return f"{message}\n{CHATGPT_WORKSPACE_LIMIT_HINT}"
    return message


def stream(
    model: Model[Literal["openai-responses"]],
    context: TranscriptContext,
    options: OpenAIResponsesOptions | None = None,
) -> AssistantMessageEventStream:
    """使用 OpenAI Responses API 生成响应."""
    options = options or {}
    compat = get_compat(model)
    normalized_context = resolve_transcript(
        context, compat["supportsMidConvoSystemMessages"]
    )
    configuration_update_effort = get_configuration_update_effort(
        model, options, compat
    )

    async def prepare(output: AssistantMessage) -> ResponsesRequest:
        if configuration_update_effort is not None:
            output["providerThinkingLevel"] = configuration_update_effort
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
        headers = {
            **client.default_headers,
            "Authorization": f"Bearer {client.api_key}",
        }
        headers.setdefault("Content-Type", "application/json")
        on_provider_stream_event = options.get("onProviderStreamEvent")
        process_options: OpenAIResponsesStreamOptions = {
            "grammarToolInputProperties": grammar_tool_input_properties,
            "applyServiceTierPricing": lambda usage, service_tier: (
                apply_service_tier_pricing(usage, service_tier, model)
            ),
        }
        if on_provider_stream_event is not None:
            process_options["onProviderStreamEvent"] = on_provider_stream_event
        if (service_tier_value := options.get("serviceTier")) is not None:
            process_options["serviceTier"] = service_tier_value
        return ResponsesRequest(
            url=client.base_url.rstrip("/") + "/responses",
            headers=headers,
            params=params,
            process_options=process_options,
        )

    return stream_responses(
        cast("Model[Any]", model),
        options,
        ResponsesStreamProtocol(
            api="openai-responses",
            pending_message="OpenAI Responses stream ended without a stop reason",
            format_error=lambda error: _format_responses_error(model, error),
        ),
        prepare,
    )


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

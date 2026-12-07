"""Azure OpenAI Responses 适配器。复用共享的 Responses 转换和流归一化；Azure 特有部分是端点/部署解析和错误格式化."""

from dataclasses import dataclass
from typing import Any, Literal, cast

from ...model.thinking import clamp_thinking_level
from ...types import (
    AssistantMessage,
    Model,
    SimpleStreamOptions,
    TranscriptContext,
)
from ...utils.http import format_provider_error, normalize_provider_error
from ...utils.identity import get_identity_headers
from ...utils.streaming import AssistantMessageEventStream
from ...utils.text import (
    get_declared_tools,
    resolve_transcript,
    resolve_transcript_tools,
)
from ..constrained_sampling import create_grammar_tool_input_properties
from ..simple_options import build_base_options, resolve_sampling_params
from .azure_config import (
    AzureEndpointOptions,
    resolve_azure_config,
    resolve_deployment_name,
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

AZURE_TOOL_CALL_PROVIDERS = {"openai", "openai-codex", "opencode", "azure"}
# OpenAI Responses 拒绝低于 16 的 max_output_tokens。
OPENAI_RESPONSES_MIN_OUTPUT_TOKENS = 16


class AzureOpenAIResponsesOptions(AzureEndpointOptions, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    reasoningEffort: Literal["minimal", "low", "medium", "high", "xhigh", "max"]
    toolChoice: str | dict[str, Any]
    reasoningSummary: Literal["auto", "detailed", "concise"] | None


@dataclass
class AzureClientConfig:
    """按请求解析出的 Azure 资源参数，供构造客户端与 URL 使用."""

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
    compat: dict[str, Any] = model.get("compat") or {}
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

    # 放在最后，使模型和请求采样参数覆盖命名的请求字段。
    sampling_params = resolve_sampling_params(
        model, reasoning_effort or "off", options.get("samplingParams")
    )
    if sampling_params:
        params.update(sampling_params)

    return params


def stream(
    model: Model[Literal["azure-openai-responses"]],
    context: TranscriptContext,
    options: AzureOpenAIResponsesOptions | None = None,
) -> AssistantMessageEventStream:
    """使用 Azure OpenAI Responses API 生成响应."""
    options = options or {}
    normalized_context = resolve_transcript(
        context, (model.get("compat") or {}).get("supportsMidConvoSystemMessages")
    )

    async def prepare(
        output: AssistantMessage,  # noqa: ARG001 - 回调签名要求本参数，调用方按位置传入，实现方不使用
    ) -> ResponsesRequest:
        deployment_name = resolve_deployment_name(
            cast("dict[str, str]", model), options
        )
        api_key = options.get("apiKey")
        if not api_key:
            raise RuntimeError(f"No API key for provider: {model['provider']}")
        client = create_client(model, api_key, options)
        compat: dict[str, Any] = model.get("compat") or {}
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
        headers = {**client.default_headers, "api-key": client.api_key}
        headers.setdefault("Content-Type", "application/json")
        process_options: OpenAIResponsesStreamOptions = {
            "grammarToolInputProperties": grammar_tool_input_properties,
        }
        on_provider_stream_event = options.get("onProviderStreamEvent")
        if on_provider_stream_event is not None:
            process_options["onProviderStreamEvent"] = on_provider_stream_event
        return ResponsesRequest(
            url=f"{client.base_url}/responses?api-version={client.api_version}",
            headers=headers,
            params=params,
            process_options=process_options,
        )

    return stream_responses(
        cast("Model[Any]", model),
        options,
        ResponsesStreamProtocol(
            api="azure-openai-responses",
            pending_message="Azure OpenAI Responses stream ended without a stop reason",
            format_error=format_azure_open_ai_error,
        ),
        prepare,
    )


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

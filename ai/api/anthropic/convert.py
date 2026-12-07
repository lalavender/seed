"""Anthropic 消息、工具与请求参数转换."""

import re
from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict, cast

from ...types import (
    CacheRetention,
    ImageContent,
    Model,
    ProviderEnv,
    TextContent,
    Tool,
    ToolResultMessage,
    TranscriptContext,
)
from ...utils.model_support import get_provider_env_value
from ...utils.text import (
    get_current_tools,
    get_initial_system_message,
    get_system_message_text,
    render_system_message_update,
    sanitize_surrogates,
)
from ..constrained_sampling import (
    get_json_schema_tool_parameters,
    prefers_json_schema_strict_sampling,
    resolve_json_schema_strict_sampling,
)
from ..transform_messages import split_error_tool_result_images, transform_messages
from .shared import (
    DEFERRED_TOOL_PLACEHOLDER,
    FINE_GRAINED_TOOL_STREAMING_BETA,
    INLINE_TOOLS_BETA,
    INTERLEAVED_THINKING_BETA,
    MESSAGE_THREADS_BETA,
    MID_CONVERSATION_OUTPUT_CONFIG_BETA,
    SERVER_SIDE_FALLBACK_BETA,
    THINKING_BINDING_CONTROLS_BETA,
    AnthropicCompatResolved,
    AnthropicEffort,
    AnthropicOptions,
    cc_tool_lookup,
)


def to_claude_code_name(name: str) -> str:
    """把通用工具名换成 Claude Code 侧的等价名."""
    return cc_tool_lookup.get(name.lower(), name)


def from_claude_code_name(name: str, tools: list[Tool] | None = None) -> str:
    """把 Claude Code 的工具名换回 seed 里的原名；有工具表时按大小写不敏感匹配."""
    if tools:
        lower_name = name.lower()
        for tool in tools:
            if tool["name"].lower() == lower_name:
                return tool["name"]
    return name


def resolve_cache_retention(
    cache_retention: CacheRetention | None = None, env: ProviderEnv | None = None
) -> CacheRetention:
    """决定缓存保留策略；显式设置优先，其次读环境变量."""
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
    """构造 cache_control 字段；不缓存时返回空字典而不是缺字段."""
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


def get_anthropic_compat(
    model: Model[Literal["anthropic-messages"]],
) -> AnthropicCompatResolved:
    """解析该模型的能力开关；按 provider 与 baseUrl 判定 OpenRouter 的特殊行为."""
    compat: dict[str, Any] = model.get("compat") or {}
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
        # 丢弃未知请求字段的网关会静默地把
        # `continue` 变成缺少先前对话的请求，因此
        # 默认仅限 Anthropic 自己的端点。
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
    """判断是否需要开服务端 fallback beta：只有配了允许回落的模型才开."""
    compat: dict[str, Any] = model.get("compat") or {}
    return len(compat.get("allowedFallbackModels") or []) > 0


def convert_image_block(image: ImageContent) -> dict[str, Any]:
    """把 seed 图片转成 Anthropic image 块，用 base64 直传."""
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
    """将内容块转换为 Anthropic API 格式."""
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
    # 如果只有图片（没有文本），添加一个占位文本块。
    if not any(block["type"] == "text" for block in blocks):
        blocks.insert(0, {"type": "text", "text": "(see attached image)"})
    return blocks


def is_o_auth_token(api_key: str) -> bool:
    """判断该凭据是否 OAuth token；两者的请求头与行为不同."""
    return "sk-ant-oat" in api_key


def normalize_tool_call_id(id: str) -> str:
    """将工具调用 ID 规范化为 Anthropic 要求的模式和长度."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", id)[:64]


def convert_tool_result(
    msg: ToolResultMessage, content: list[TextContent | ImageContent] | None = None
) -> dict[str, Any]:
    """把工具结果消息转成 Anthropic tool_result 块."""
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
    """转换结果：请求体消息与每个 assistant 消息的思考等级映射."""

    messages: list[dict[str, Any]] = field(default_factory=list)
    assistant_levels: dict[int, AnthropicEffort] = field(default_factory=dict)


def convert_messages(
    transformed_messages: list[Any],
    is_o_auth_token: bool,
    cache_control: dict[str, Any] | None = None,
    *,
    allow_empty_signature: bool = False,
    managed_provider: str | None = None,
    convert_tool_definitions: Any = None,
) -> ConvertedAnthropicMessages:
    """把对话记录转换为 Anthropic 消息参数."""
    params: list[dict[str, Any]] = []
    assistant_levels: dict[int, AnthropicEffort] = {}
    # 后续 system 消息会被暂存，并直接发在下一条
    # assistant 消息之前（或对话记录末尾）。
    pending_system_messages: list[dict[str, Any]] = []

    def flush_pending_system_messages() -> None:
        """把累积的 system 消息在合适位置刷出，避免中途 system 消息被拒绝."""
        params.extend(pending_system_messages)
        pending_system_messages.clear()

    index = 0
    while index < len(transformed_messages):
        msg = transformed_messages[index]

        if msg["role"] == "system":
            # 只有当模型原生支持时，后续 system 消息才会到达这里；
            # 否则对话记录已提前折叠。
            text = render_system_message_update(msg)
            blocks: list[dict[str, Any]] = []
            if text:
                blocks.append({"type": "text", "text": sanitize_surrogates(text)})
            if convert_tool_definitions is not None:
                added = msg.get("toolsAdded") or []
                redefined = {tool["name"] for tool in added}
                for tool in msg.get("toolsRemoved") or []:
                    # 同名的新定义会替换旧定义。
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
                    # Redacted thinking：把不透明载荷原样传回。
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
                    # 如果签名缺失（例如来自中止的流），
                    # 除非模型接受空块，否则转换为纯文本。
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
            # Anthropic 会拒绝包含非文本内容的错误工具结果，
            # 因此这些图片会放在该轮所有工具结果之后。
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

    # 在最后一条 user 或 system 消息上添加 cache_control，以缓存对话历史。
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
    """判断该值是否为合法的 Anthropic effort 档位."""
    return value in ("low", "medium", "high", "xhigh", "max")


def insert_thinking_level_messages(
    converted: ConvertedAnthropicMessages, active_effort: AnthropicEffort
) -> list[dict[str, Any]]:
    """按历史 thinking 等级插入切换消息，让多轮思考等级变化对模型可见."""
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
    """判断是否开启细粒度工具输入流；模型不支持 eager 流式时才走 beta."""
    return (
        bool(get_current_tools(context["messages"]))
        and not get_anthropic_compat(model)["supportsEagerToolInputStreaming"]
    )


# Anthropic 严格工具模式会因这些关键字而拒绝整个请求并返回 400。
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
    """判断该 schema 关键字在严格模式下是否会被 Anthropic 拒绝."""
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
    *,
    disable_preferred_strict_tools: bool = False,
) -> list[dict[str, Any]]:
    """把 seed 工具转成 Anthropic 工具定义；按凭据与模型能力决定严格模式与流式字段."""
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
        # 保留共享定义，使属性 $ref 仍可解析，并保留
        # additionalProperties，让模型知道是否允许额外参数。
        # 其他根关键字不保留：Anthropic 会拒绝根级的
        # anyOf/oneOf/allOf 并返回 400。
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
    """把 Anthropic 停止原因映射成 seed 的 stopReason."""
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
    """把 seed 的 thinking 等级映射成 Anthropic effort；映射表优先."""
    mapped = (model.get("thinkingLevelMap") or {}).get(level) if level else None
    if isinstance(mapped, str):
        return cast("AnthropicEffort", mapped)
    if level in ("minimal", "low"):
        return "low"
    if level == "medium":
        return "medium"
    return "high"


class BetaFeatureFlags(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    isOAuthToken: bool
    # 工具变更以原生 tool_addition / tool_removal 块发送。
    nativeToolChanges: bool
    # 该会话使用 message threads。
    messageThreads: bool


def get_beta_features(
    model: Model[Literal["anthropic-messages"]],
    context: TranscriptContext,
    options: AnthropicOptions | None,
    flags: BetaFeatureFlags,
) -> list[str]:
    """收集本次请求要带的 beta 特性标记；不支持的模型上不加."""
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
    compat: dict[str, Any] = model.get("compat") or {}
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


class BuildParamsFlags(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    # 发送 strict：在 Anthropic 本次请求或会话中拒绝过
    # 没有严格 schema 的 "prefer" 工具之后。
    disablePreferredStrictTools: bool
    # 该会话使用 message threads，因此发送 threads beta。
    messageThreads: bool


def build_params(
    model: Model[Literal["anthropic-messages"]],
    context: TranscriptContext,
    is_o_auth_token: bool,
    options: AnthropicOptions | None,
    flags: BuildParamsFlags,
) -> dict[str, Any]:
    """构建 Messages API 请求；返回参数及内部簿记字段."""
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
    compat_raw: dict[str, Any] = model.get("compat") or {}

    def convert_tool_definitions(
        tools: list[Tool], tool_cache_control: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """把工具转成 Anthropic 定义并附加缓存控制."""
        definitions = convert_tools(
            tools,
            is_o_auth_token,
            compat["supportsEagerToolInputStreaming"],
            compat["supportsStrictTools"],
            tool_cache_control,
            disable_preferred_strict_tools=flags.get(
                "disablePreferredStrictTools", False
            ),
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
    # 禁用 thinking 时，effort 不能在消息之间变化，因此 "off"
    # 不发送 effort 标记。
    effort_messages = (
        compat_raw.get("supportsMidConvoEffort") is True and not thinking_disabled
    )
    converted = convert_messages(
        conversation_messages,
        is_o_auth_token,
        cache_control,
        allow_empty_signature=compat["allowEmptySignature"],
        managed_provider=model["provider"] if effort_messages else None,
        convert_tool_definitions=(
            convert_tool_definitions if native_tool_changes else None
        ),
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

    # 使用 OAuth token 时，必须包含 Claude Code 身份。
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

    # Temperature 与扩展 thinking 不兼容，且
    # Claude Opus 4.7+ 不支持。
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
        # 初始工具保持激活，缓存断点设在最后一个工具上，
        # 其后是占位符。此后列表不再变化。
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
        # 不发送 effort，因此使用模型默认值。Anthropic 会拒绝
        # 禁用 thinking 时的 `block_binding`。
        params["thinking"] = {"type": "disabled"}
    elif effort_messages:
        # 托管 effort 的模型使用自适应 thinking，使前缀不匹配可以
        # 被丢弃，而不是持续表现为 400 响应。
        params["thinking"] = {
            "type": "adaptive",
            "display": options.get("thinkingDisplay") or "summarized",
            "block_binding": {"prefix_mismatch_behavior": "drop_block"},
        }
        # Effort 标记为每次回复设定级别。顶层 effort 是
        # 缓存 prompt 的一部分，因此固定为 "low"：组织
        # 可以限制 effort 并拒绝超过上限的请求。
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

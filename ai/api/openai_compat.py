"""Compatibility detection for the OpenAI completions adapter.

``detectCompat()`` / ``getCompat()``. Kept in its own module because every
conversion helper needs the resolved compat, and the adapter file itself is
still growing.
"""

from typing import Literal, NotRequired, TypedDict, cast

from ..providers.model_schema import CacheRetention
from ..types import Model, ProviderEnv
from ..utils.provider_env import get_provider_env_value

type ThinkingFormat = Literal[
    "openai",
    "openrouter",
    "deepseek",
    "together",
    "baseten",
    "zai",
    "qwen",
    "chat-template",
    "qwen-chat-template",
    "string-thinking",
    "ant-ling",
]


class ResolvedOpenAICompletionsCompat(TypedDict):
    """``OpenAICompletionsCompat`` with every field the adapter reads resolved."""

    supportsStore: bool
    supportsDeveloperRole: bool
    supportsReasoningEffort: bool
    supportsUsageInStreaming: bool
    supportsFinishReason: bool
    maxTokensField: Literal["max_completion_tokens", "max_tokens"]
    requiresToolResultName: bool
    requiresAssistantAfterToolResult: bool
    requiresNonNullAssistantContent: bool
    requiresToolsWithToolHistory: bool
    requiresThinkingAsText: bool
    requiresReasoningContentOnAssistantMessages: bool
    thinkingFormat: ThinkingFormat
    openRouterRouting: dict[str, object]
    vercelGatewayRouting: dict[str, object]
    chatTemplateKwargs: dict[str, object]
    chatTemplateArgs: dict[str, object]
    zaiToolStream: bool
    supportsThinkingTokenBudget: bool
    thinkingTokenBudgetField: NotRequired[str]
    supportsStrictMode: bool
    supportsOpenAIGrammarTools: bool
    supportsMidConvoSystemMessages: bool
    supportsMidConvoToolAdditions: bool
    cacheControlFormat: NotRequired[Literal["anthropic"]]
    sendSessionAffinityHeaders: bool
    sessionAffinityFormat: Literal["openai", "openai-nosession", "openrouter"]
    supportsLongCacheRetention: bool
    promptCacheKeyMode: NotRequired[Literal["auto", "enabled", "disabled"]]
    vllmPriority: NotRequired[float]


def detect_compat(
    model: Model[Literal["openai-completions"]],
) -> ResolvedOpenAICompletionsCompat:
    """Auto-detect compatibility settings from provider name and baseUrl.

    Used as the base when ``model.compat`` is not set; explicit ``model.compat``
    entries override these detected values.
    """
    provider = model["provider"]
    base_url = model["baseUrl"]

    is_zai = (
        provider in ("zai", "zai-coding-cn")
        or "api.z.ai" in base_url
        or "open.bigmodel.cn" in base_url
    )
    is_together = (
        provider == "together"
        or "api.together.ai" in base_url
        or "api.together.xyz" in base_url
    )
    is_moonshot = (
        provider in ("moonshotai", "moonshotai-cn") or "api.moonshot." in base_url
    )
    is_open_router = provider == "openrouter" or "openrouter.ai" in base_url
    is_cloudflare_workers_ai = (
        provider == "cloudflare-workers-ai" or "api.cloudflare.com" in base_url
    )
    is_cloudflare_ai_gateway = (
        provider == "cloudflare-ai-gateway" or "gateway.ai.cloudflare.com" in base_url
    )
    is_nvidia = provider == "nvidia" or "integrate.api.nvidia.com" in base_url
    is_ant_ling = provider == "ant-ling" or "api.ant-ling.com" in base_url
    is_cerebras = provider == "cerebras" or "cerebras.ai" in base_url
    is_deep_seek = provider == "deepseek" or "deepseek.com" in base_url.lower()

    is_non_standard = (
        is_nvidia
        or is_cerebras
        or provider == "xai"
        or "api.x.ai" in base_url
        or is_together
        or "chutes.ai" in base_url
        or is_deep_seek
        or is_zai
        or is_moonshot
        or provider == "opencode"
        or "opencode.ai" in base_url
        or is_cloudflare_workers_ai
        or is_cloudflare_ai_gateway
        or is_ant_ling
    )

    use_max_tokens = (
        "chutes.ai" in base_url
        or is_deep_seek
        or is_moonshot
        or is_cloudflare_ai_gateway
        or is_together
        or is_nvidia
        or is_ant_ling
        or is_zai
    )

    is_grok = provider == "xai" or "api.x.ai" in base_url
    is_open_router_developer_role_model = is_open_router and (
        model["id"].startswith("anthropic/") or model["id"].startswith("openai/")
    )
    cache_control_format: Literal["anthropic"] | None = (
        "anthropic"
        if provider == "openrouter" and model["id"].startswith("anthropic/")
        else None
    )

    compat: ResolvedOpenAICompletionsCompat = {
        "supportsStore": not is_non_standard,
        "supportsDeveloperRole": is_open_router_developer_role_model
        or (not is_non_standard and not is_open_router),
        "supportsReasoningEffort": not (
            is_grok
            or is_zai
            or is_moonshot
            or is_together
            or is_cloudflare_ai_gateway
            or is_nvidia
            or is_ant_ling
        ),
        "supportsUsageInStreaming": True,
        "supportsFinishReason": True,
        "maxTokensField": "max_tokens" if use_max_tokens else "max_completion_tokens",
        "requiresToolResultName": False,
        "requiresAssistantAfterToolResult": False,
        "requiresNonNullAssistantContent": False,
        "requiresToolsWithToolHistory": False,
        "requiresThinkingAsText": False,
        "requiresReasoningContentOnAssistantMessages": is_deep_seek,
        "thinkingFormat": (
            "deepseek"
            if is_deep_seek
            else "zai"
            if is_zai
            else "together"
            if is_together
            else "ant-ling"
            if is_ant_ling
            else "openrouter"
            if is_open_router
            else "openai"
        ),
        "openRouterRouting": {},
        "vercelGatewayRouting": {},
        "chatTemplateKwargs": {},
        "chatTemplateArgs": {},
        "zaiToolStream": False,
        "supportsThinkingTokenBudget": False,
        # OpenAI compatibility alone does not imply strict JSON-schema tool support.
        "supportsStrictMode": False,
        "supportsOpenAIGrammarTools": False,
        "supportsMidConvoSystemMessages": False,
        "supportsMidConvoToolAdditions": False,
        "sendSessionAffinityHeaders": is_open_router,
        "sessionAffinityFormat": "openrouter" if is_open_router else "openai",
        "supportsLongCacheRetention": not (
            is_together
            or is_cloudflare_workers_ai
            or is_cloudflare_ai_gateway
            or is_nvidia
            or is_ant_ling
        ),
    }
    if cache_control_format is not None:
        compat["cacheControlFormat"] = cache_control_format
    return compat


def get_compat(
    model: Model[Literal["openai-completions"]],
) -> ResolvedOpenAICompletionsCompat:
    """Resolved compatibility settings: auto-detected, then overridden by ``model.compat``."""
    detected = detect_compat(model)
    explicit = model.get("compat")
    if not explicit:
        return detected

    detected_map = cast("dict[str, object]", detected)

    def pick(key: str) -> object:
        value = explicit.get(key)
        return detected_map[key] if value is None else value

    resolved: ResolvedOpenAICompletionsCompat = {
        "supportsStore": bool(pick("supportsStore")),
        "supportsDeveloperRole": bool(pick("supportsDeveloperRole")),
        "supportsReasoningEffort": bool(pick("supportsReasoningEffort")),
        "supportsUsageInStreaming": bool(pick("supportsUsageInStreaming")),
        "supportsFinishReason": bool(pick("supportsFinishReason")),
        "maxTokensField": pick("maxTokensField"),  # type: ignore[typeddict-item]
        "requiresToolResultName": bool(pick("requiresToolResultName")),
        "requiresAssistantAfterToolResult": bool(
            pick("requiresAssistantAfterToolResult")
        ),
        "requiresNonNullAssistantContent": bool(
            pick("requiresNonNullAssistantContent")
        ),
        "requiresToolsWithToolHistory": bool(pick("requiresToolsWithToolHistory")),
        "requiresThinkingAsText": bool(pick("requiresThinkingAsText")),
        "requiresReasoningContentOnAssistantMessages": bool(
            pick("requiresReasoningContentOnAssistantMessages")
        ),
        "thinkingFormat": pick("thinkingFormat"),  # type: ignore[typeddict-item]
        "openRouterRouting": explicit.get("openRouterRouting") or {},
        "vercelGatewayRouting": explicit.get("vercelGatewayRouting")
        or detected["vercelGatewayRouting"],
        "chatTemplateKwargs": explicit.get("chatTemplateKwargs")
        or detected["chatTemplateKwargs"],
        "chatTemplateArgs": explicit.get("chatTemplateArgs")
        or detected["chatTemplateArgs"],
        "zaiToolStream": bool(pick("zaiToolStream")),
        "supportsThinkingTokenBudget": bool(pick("supportsThinkingTokenBudget")),
        "supportsStrictMode": bool(pick("supportsStrictMode")),
        "supportsOpenAIGrammarTools": bool(pick("supportsOpenAIGrammarTools")),
        "supportsMidConvoSystemMessages": bool(pick("supportsMidConvoSystemMessages")),
        "supportsMidConvoToolAdditions": bool(pick("supportsMidConvoToolAdditions")),
        "sendSessionAffinityHeaders": bool(pick("sendSessionAffinityHeaders")),
        "sessionAffinityFormat": cast(
            "Literal['openai', 'openai-nosession', 'openrouter']",
            pick("sessionAffinityFormat"),
        ),
        "supportsLongCacheRetention": bool(pick("supportsLongCacheRetention")),
    }
    if thinking_token_budget_field_value := explicit.get("thinkingTokenBudgetField"):
        resolved["thinkingTokenBudgetField"] = str(thinking_token_budget_field_value)
    elif "thinkingTokenBudgetField" in detected:
        resolved["thinkingTokenBudgetField"] = detected["thinkingTokenBudgetField"]
    if (cache_control_format_value := explicit.get("cacheControlFormat")) is not None:
        resolved["cacheControlFormat"] = cache_control_format_value
    elif "cacheControlFormat" in detected:
        resolved["cacheControlFormat"] = detected["cacheControlFormat"]
    if (prompt_cache_key_mode_value := explicit.get("promptCacheKeyMode")) is not None:
        resolved["promptCacheKeyMode"] = prompt_cache_key_mode_value
    if vllm_priority_value := explicit.get("vllmPriority"):
        resolved["vllmPriority"] = float(vllm_priority_value)
    return resolved


def resolve_cache_retention(
    cache_retention: CacheRetention | None = None, env: ProviderEnv | None = None
) -> CacheRetention:
    """``resolveCacheRetention()`` from the adapter: explicit value, then env, then "short"."""
    if cache_retention:
        return cache_retention
    if get_provider_env_value("SEED_CACHE_RETENTION", env) == "long":
        return "long"
    return "short"


__all__ = [
    "ResolvedOpenAICompletionsCompat",
    "ThinkingFormat",
    "detect_compat",
    "get_compat",
    "resolve_cache_retention",
]

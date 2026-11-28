"""与 provider 无关的 token 与思考预算计算。"""

import math
from typing import Any, cast

from ...model.models_thinking import clamp_thinking_level
from ...providers.model_schema import ModelThinkingLevel, ThinkingLevel
from ...types import (
    Model,
    SamplingParams,
    SimpleStreamOptions,
    StreamOptions,
    ThinkingBudgets,
    TranscriptContext,
)
from ...utils.estimate import estimate_context_tokens

CONTEXT_SAFETY_TOKENS = 4096
# OpenRouter counts the input with its own tokenizer and rejects input + max_tokens
# above the window before routing; it counted prose up to 12% above the provider.
CONTEXT_SAFETY_RATIO = 0.15
# The 15% margin is kept only while it leaves at least this much output. Otherwise
# (a nearly full large window, or any small window such as a 32k local model) only
# the fixed margin is kept, and output is capped at this size.
MIN_OUTPUT_WITH_RATIO_MARGIN = 32768
MIN_MAX_TOKENS = 1

#: Tokens always left for the answer when a thinking budget shares the response ceiling.
MIN_ANSWER_TOKENS = 1024

DEFAULT_THINKING_BUDGETS: ThinkingBudgets = {
    "minimal": 1024,
    "low": 2048,
    "medium": 8192,
    "high": 16384,
}


def clamp_max_tokens_to_context(
    model: Model[Any], context: TranscriptContext, max_tokens: int
) -> int:
    """Fit ``maxTokens`` into the context window, leaving room for the input being
    counted higher than estimated."""
    if model["contextWindow"] <= 0:
        return max(MIN_MAX_TOKENS, max_tokens)
    input_tokens = estimate_context_tokens(context)["tokens"]
    margin = max(CONTEXT_SAFETY_TOKENS, _ceil(input_tokens * CONTEXT_SAFETY_RATIO))
    room = model["contextWindow"] - input_tokens - margin
    if room < MIN_OUTPUT_WITH_RATIO_MARGIN:
        room = min(
            MIN_OUTPUT_WITH_RATIO_MARGIN,
            model["contextWindow"] - input_tokens - CONTEXT_SAFETY_TOKENS,
        )
    return min(max_tokens, max(MIN_MAX_TOKENS, room))


def resolve_sampling_params(
    model: Any,  # Model[Api] or an Image/Classifier model: only sampling fields are read
    thinking_level: ModelThinkingLevel,
    request_params: SamplingParams | None = None,
) -> SamplingParams | None:
    effective_thinking_level = clamp_thinking_level(model, thinking_level)
    thinking_level_params = (model.get("samplingParamsByThinkingLevel") or {}).get(
        effective_thinking_level
    )
    if model.get("samplingParams") or thinking_level_params or request_params:
        return {
            **(model.get("samplingParams") or {}),
            **(thinking_level_params or {}),
            **(request_params or {}),
        }
    return None


def build_base_options(
    model: Model[Any],
    context: TranscriptContext,
    options: SimpleStreamOptions | None = None,
    api_key: str | None = None,
) -> StreamOptions:
    options = options or {}
    base: StreamOptions = {}
    sampling_params = resolve_sampling_params(
        model, options.get("reasoning") or "off", options.get("samplingParams")
    )

    def put(key: str, value: Any) -> None:
        if value is not None:
            cast("dict[str, Any]", base)[key] = value

    put("temperature", options.get("temperature"))
    put("samplingParams", sampling_params)
    base["maxTokens"] = clamp_max_tokens_to_context(
        model, context, options.get("maxTokens") or model["maxTokens"]
    )
    for key in (
        "signal",
        "telemetry",
        "transport",
        "cacheRetention",
        "sessionId",
        "disableContinuation",
        "headers",
        "identity",
        "onPayload",
        "onResponse",
        "onProviderStreamEvent",
        "timeoutMs",
        "websocketConnectTimeoutMs",
        "maxRetries",
        "maxRetryDelayMs",
        "metadata",
        "env",
        "fetch",
    ):
        put(key, options.get(key))
    put("apiKey", api_key or options.get("apiKey"))
    return base


def clamp_reasoning(effort: ThinkingLevel | None) -> Any:
    return "high" if effort in ("xhigh", "max") else effort


def thinking_budget_for_level(
    reasoning_level: ThinkingLevel, custom_budgets: ThinkingBudgets | None = None
) -> int:
    budgets: dict[str, int] = {}
    budgets.update(cast("dict[str, int]", DEFAULT_THINKING_BUDGETS))
    if custom_budgets:
        budgets.update(cast("dict[str, int]", custom_budgets))
    level = clamp_reasoning(reasoning_level)
    return int(budgets[level])


def clamp_thinking_budget_to_answer_room(thinking_budget: int, ceiling: int) -> int:
    """Cap a thinking budget so at least ``MIN_ANSWER_TOKENS`` remain under a shared ceiling."""
    return min(thinking_budget, max(0, ceiling - MIN_ANSWER_TOKENS))


def adjust_max_tokens_for_thinking(
    base_max_tokens: int | None,
    model_max_tokens: int,
    reasoning_level: ThinkingLevel,
    custom_budgets: ThinkingBudgets | None = None,
) -> dict[str, int]:
    """Split a response ceiling between thinking and the answer.

    ``baseMaxTokens`` is None when the caller set no explicit cap; the model cap
    then holds both thinking and the answer.
    """
    thinking_budget = thinking_budget_for_level(reasoning_level, custom_budgets)
    max_tokens = (
        model_max_tokens
        if base_max_tokens is None
        else min(base_max_tokens + thinking_budget, model_max_tokens)
    )
    if max_tokens <= thinking_budget:
        thinking_budget = clamp_thinking_budget_to_answer_room(
            thinking_budget, max_tokens
        )
    return {"maxTokens": max_tokens, "thinkingBudget": thinking_budget}


def _ceil(value: float) -> int:
    return math.ceil(value)

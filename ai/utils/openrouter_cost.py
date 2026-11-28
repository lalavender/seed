"""OpenRouter 成本计算。"""

from typing import Any, TypedDict

from ..types import Usage

type OpenRouterFiniteCost = float


class OpenRouterCostDetails(TypedDict, total=False):
    # Total inference cost billed through the user's upstream provider account, when available.
    upstream_inference_cost: float | None
    # Upstream cost for prompt processing, including any provider-side cache pricing.
    upstream_inference_prompt_cost: float
    # Upstream cost for completion generation.
    upstream_inference_completions_cost: float
    # Metered server-tool cost already included in OpenRouter's charged ``cost``.
    server_tool_cost: float | None


class OpenRouterUsageAccounting(TypedDict):
    # Amount charged to the user's OpenRouter account.
    cost: float | None
    # Whether OpenRouter used the user's upstream provider key.
    is_byok: bool
    cost_details: OpenRouterCostDetails | None


def _is_valid_cost(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and value >= 0
        and value != float("inf")
    )


def is_open_router_model(model: dict[str, Any]) -> bool:
    return model.get("provider") == "openrouter" or "openrouter.ai" in model.get(
        "baseUrl", ""
    )


def apply_open_router_reported_cost(
    usage: Usage, reported: OpenRouterUsageAccounting
) -> None:
    """Replace the catalog total with OpenRouter's billed cost when the response has valid accounting."""
    cost = reported.get("cost")
    if not _is_valid_cost(cost):
        return

    cost_value = float(cost)  # type: ignore[arg-type]
    if reported.get("is_byok") is False:
        usage["cost"]["total"] = cost_value
        usage["cost"]["totalFromProvider"] = True
        return

    if reported.get("is_byok") is True:
        details = reported.get("cost_details")
        if not details:
            return
        upstream_cost: Any = details.get("upstream_inference_cost")
        if upstream_cost is None:
            prompt_cost = details.get("upstream_inference_prompt_cost")
            completions_cost = details.get("upstream_inference_completions_cost")
            if not _is_valid_cost(prompt_cost) or not _is_valid_cost(completions_cost):
                return
            upstream_cost = prompt_cost + completions_cost  # type: ignore[operator]
        if not _is_valid_cost(upstream_cost):
            return
        usage["cost"]["total"] = cost_value + float(upstream_cost)
        usage["cost"]["totalFromProvider"] = True

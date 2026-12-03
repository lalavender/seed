"""OpenRouter 成本计算。"""

import math
from typing import Any, TypedDict, TypeGuard

from ..types import Usage


class OpenRouterCostDetails(TypedDict, total=False):
    # 通过用户上游 provider 账户计费的总推理成本（如有）。
    upstream_inference_cost: float | None
    # 上游 prompt 处理成本，包括 provider 侧缓存定价。
    upstream_inference_prompt_cost: float
    # 上游 completion 生成成本。
    upstream_inference_completions_cost: float
    # 已包含在 OpenRouter 收取的 ``cost`` 中的计量服务工具成本。
    server_tool_cost: float | None


class OpenRouterUsageAccounting(TypedDict):
    # 向用户 OpenRouter 账户收取的金额。
    cost: float | None
    # OpenRouter 是否使用了用户的上游 provider key。
    is_byok: bool
    cost_details: OpenRouterCostDetails | None


def _is_valid_cost(value: Any) -> TypeGuard[int | float]:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and value >= 0
        and math.isfinite(value)
    )


def is_open_router_model(model: dict[str, Any]) -> bool:
    return model.get("provider") == "openrouter" or "openrouter.ai" in model.get(
        "baseUrl", ""
    )


def apply_open_router_reported_cost(
    usage: Usage, reported: OpenRouterUsageAccounting
) -> None:
    """当响应包含有效计费信息时，用 OpenRouter 收取的成本替换目录总成本。"""
    cost = reported.get("cost")
    if not _is_valid_cost(cost):
        return

    cost_value = float(cost)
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
            upstream_cost = prompt_cost + completions_cost
        if not _is_valid_cost(upstream_cost):
            return
        usage["cost"]["total"] = cost_value + float(upstream_cost)
        usage["cost"]["totalFromProvider"] = True

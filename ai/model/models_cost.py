"""Cost calculation helpers.

They live here and ``ai.models`` will re-export them once it exists.
"""

from ..providers.model_schema import ModelCostRates
from ..types import AnyModel, Cost, Usage


def calculate_cost(model: AnyModel, usage: Usage) -> Cost:
    """Fill ``usage.cost`` from the model's catalog rates.

    Request-wide pricing tiers apply when total request input exceeds their
    threshold. Anthropic charges 2x base input for 1h cache writes.
    """
    input_tokens = usage["input"] + usage["cacheRead"] + usage["cacheWrite"]
    rates: ModelCostRates = model["cost"]
    matched_threshold: float = -1
    for tier in model["cost"].get("tiers") or []:
        threshold = tier["inputTokensAbove"]
        if input_tokens > threshold > matched_threshold:
            rates = tier
            matched_threshold = threshold

    long_write = usage.get("cacheWrite1h") or 0
    short_write = usage["cacheWrite"] - long_write
    cost = usage["cost"]
    cost["input"] = (rates["input"] / 1_000_000) * usage["input"]
    cost["output"] = (rates["output"] / 1_000_000) * usage["output"]
    cost["cacheRead"] = (rates["cacheRead"] / 1_000_000) * usage["cacheRead"]
    cost["cacheWrite"] = (
        rates["cacheWrite"] * short_write + rates["input"] * 2 * long_write
    ) / 1_000_000
    cost["total"] = (
        cost["input"] + cost["output"] + cost["cacheRead"] + cost["cacheWrite"]
    )
    cost["totalFromProvider"] = False
    return cost

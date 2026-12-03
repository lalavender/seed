"""成本计算 helper。

它们放在这里，``ai.models`` 存在后会重新导出。
"""

from ..providers.model_schema import ModelCostRates
from ..types import AnyModel, Cost, Usage


def calculate_cost(model: AnyModel, usage: Usage) -> Cost:
    """根据模型目录费率填充 ``usage.cost``。

    当请求总输入超过阈值时应用请求级定价层级。Anthropic 对 1 小时缓存写入按基础输入价格的 2 倍收费。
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

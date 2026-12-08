"""提示缓存保温的判定。

真正的保温定时器还没有接；这里先固定判定规则，供后续调度器复用。
"""

from typing import Any

MIN_AVOIDED_COST_USD = 0.05
IDLE_WINDOW_SECONDS = 30 * 60


def cache_lifetime_seconds(model: dict[str, Any]) -> float | None:
    """返回模型声明的短缓存寿命；未声明时返回 ``None``。"""
    cache = model.get("promptCache") or {}
    if not isinstance(cache, dict):
        return None
    short = cache.get("short")
    long = cache.get("long")
    value = short if isinstance(short, (int, float)) else long
    return float(value) if isinstance(value, (int, float)) and value > 0 else None


def should_warm_cache(
    model: dict[str, Any],
    idle_seconds: float,
    avoided_cost_usd: float,
) -> bool:
    """判断一次空闲保温是否划算。

    只有在模型声明了缓存寿命、空闲已接近寿命、且预计省下的费用达到门槛时
    才执行。``idle_seconds`` 从最近一次请求结束算起。
    """
    lifetime = cache_lifetime_seconds(model)
    if lifetime is None:
        return False
    if avoided_cost_usd < MIN_AVOIDED_COST_USD:
        return False
    if idle_seconds < 0 or idle_seconds > IDLE_WINDOW_SECONDS:
        return False
    return idle_seconds >= lifetime * 0.8

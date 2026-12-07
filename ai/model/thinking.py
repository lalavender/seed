"""Thinking 级别 helper.

它们放在这里，``ai.models`` 存在后会重新导出。
"""

from typing import Any

from ..types import Model, ModelThinkingLevel
from ..utils.model_support import models_are_equal as models_are_equal

EXTENDED_THINKING_LEVELS: list[ModelThinkingLevel] = [
    "off",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
]


def get_supported_thinking_levels(model: Model[Any]) -> list[ModelThinkingLevel]:
    """此模型接受的 thinking 级别。不支持 reasoning 的模型只有 "off"."""
    if not model.get("reasoning"):
        return ["off"]

    supported: list[ModelThinkingLevel] = []
    level_map = model.get("thinkingLevelMap") or {}
    for level in EXTENDED_THINKING_LEVELS:
        mapped = level_map.get(level)
        if mapped is None and level in level_map:
            continue  # 显式标记为不支持
        if level in ("xhigh", "max") and mapped is None:
            continue
        supported.append(level)
    return supported


def clamp_thinking_level(
    model: Model[Any], level: ModelThinkingLevel
) -> ModelThinkingLevel:
    """模型支持的最接近级别，优先更高级别而不是更低级别."""
    available_levels = get_supported_thinking_levels(model)
    if level in available_levels:
        return level

    try:
        requested_index = EXTENDED_THINKING_LEVELS.index(level)
    except ValueError:
        return available_levels[0] if available_levels else "off"

    for candidate in EXTENDED_THINKING_LEVELS[requested_index:]:
        if candidate in available_levels:
            return candidate
    for candidate in reversed(EXTENDED_THINKING_LEVELS[:requested_index]):
        if candidate in available_levels:
            return candidate
    return available_levels[0] if available_levels else "off"

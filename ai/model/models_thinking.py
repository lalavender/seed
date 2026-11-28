"""Thinking-level helpers.

They live here and ``ai.models`` will re-export them once it exists.
"""

from typing import Any

from ..providers.model_schema import ModelThinkingLevel
from ..types import Model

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
    """The thinking levels this model accepts. Models without reasoning support only "off"."""
    if not model.get("reasoning"):
        return ["off"]

    supported: list[ModelThinkingLevel] = []
    level_map = model.get("thinkingLevelMap") or {}
    for level in EXTENDED_THINKING_LEVELS:
        mapped = level_map.get(level)
        if mapped is None and level in level_map:
            continue  # explicitly marked unsupported
        if level in ("xhigh", "max") and mapped is None:
            continue
        supported.append(level)
    return supported


def clamp_thinking_level(
    model: Model[Any], level: ModelThinkingLevel
) -> ModelThinkingLevel:
    """The closest level the model supports, preferring higher levels over lower ones."""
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


def models_are_equal(a: Any, b: Any) -> bool:
    """Whether two models are the same type, id, and provider."""
    if not a or not b:
        return False
    return (
        (a.get("type") or "chat") == (b.get("type") or "chat")
        and a["id"] == b["id"]
        and a["provider"] == b["provider"]
    )

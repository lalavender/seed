"""Builds the JSON Schemas for model metadata and declares the matching Python
types. The schemas and the types are written next to each other and kept in
sync by hand.
"""

from collections.abc import Mapping
from typing import Any, Literal, NotRequired, TypedDict

from .schema_builders import (
    Schema,
    arr,
    int_,
    nul,
    num,
    one_of,
    open_object,
    opt,
    str_,
    union,
)

THINKING_LEVELS = ("minimal", "low", "medium", "high", "xhigh", "max")
MODEL_THINKING_LEVELS = ("off", *THINKING_LEVELS)
MODEL_INPUT_MODALITIES = ("text", "image")
CACHE_RETENTIONS = ("none", "short", "long")
MODEL_PROMPT_CACHE_RETENTIONS = ("short", "long")

ThinkingLevelSchema = one_of(THINKING_LEVELS)
ModelThinkingLevelSchema = one_of(MODEL_THINKING_LEVELS)
ModelInputModalitySchema = one_of(MODEL_INPUT_MODALITIES)
CacheRetentionSchema = one_of(CACHE_RETENTIONS)

_thinking_level_map_value_schema = union([str_(), nul()])
ThinkingLevelMapSchema = open_object(
    {
        "off": opt(_thinking_level_map_value_schema),
        "minimal": opt(_thinking_level_map_value_schema),
        "low": opt(_thinking_level_map_value_schema),
        "medium": opt(_thinking_level_map_value_schema),
        "high": opt(_thinking_level_map_value_schema),
        "xhigh": opt(_thinking_level_map_value_schema),
        "max": opt(_thinking_level_map_value_schema),
    },
    {
        "description": (
            "Provider value sent for each thinking level. null marks a level unsupported. "
            "Levels the model does not map use the provider's default value through high; "
            "xhigh and max are unsupported."
        )
    },
)

_prompt_cache_lifetime_schema = num({"exclusiveMinimum": 0})
ModelPromptCacheSchema = open_object(
    {
        "short": opt(_prompt_cache_lifetime_schema),
        "long": opt(_prompt_cache_lifetime_schema),
    },
    {
        "description": (
            "Best-effort prompt cache lifetime in seconds for the short and long retention tiers. "
            "Seed warms only tiers with a known lifetime."
        )
    },
)

_model_cost_rates_properties = {
    "input": num({"description": "Input cost in USD per million tokens."}),
    "output": num({"description": "Output cost in USD per million tokens."}),
    "cacheRead": num({"description": "Cache-read cost in USD per million tokens."}),
    "cacheWrite": num({"description": "Cache-write cost in USD per million tokens."}),
}

ModelCostRatesSchema = open_object(_model_cost_rates_properties)
ModelCostTierSchema = open_object(
    {
        "inputTokensAbove": num(
            {
                "description": "Use this tier when total request input exceeds this token count."
            }
        ),
        **_model_cost_rates_properties,
    }
)
ModelCostSchema = open_object(
    {
        **_model_cost_rates_properties,
        "tiers": opt(
            arr(
                ModelCostTierSchema,
                {
                    "description": (
                        "Request-wide pricing tiers. The highest matching input threshold applies "
                        "to the full request."
                    )
                },
            )
        ),
    }
)

_model_image_resize_properties = {
    "maxWidth": opt(int_({"minimum": 1})),
    "maxHeight": opt(int_({"minimum": 1})),
    "maxBytes": opt(
        int_(
            {
                "minimum": 1,
                "description": "Maximum base64-encoded payload size in bytes.",
            }
        )
    ),
    "jpegQuality": opt(int_({"minimum": 1, "maximum": 100})),
}


def _model_image_resize_options(options: Mapping[str, Any] | None = None) -> Schema:
    return open_object(_model_image_resize_properties, options)


ModelImageResizeOptionsSchema = _model_image_resize_options()

ModelImageInputLimitsSchema = open_object(
    {
        "resize": opt(
            _model_image_resize_options(
                {
                    "description": (
                        "Cache-safe resize profile applied before a new image enters "
                        "conversation history."
                    )
                }
            )
        ),
        "maxPerMessage": opt(
            int_(
                {
                    "minimum": 1,
                    "description": "Maximum images accepted in one provider message.",
                }
            )
        ),
        "maxPerRequest": opt(
            int_(
                {
                    "minimum": 1,
                    "description": "Maximum images accepted across one provider request.",
                }
            )
        ),
    }
)

ModelInputLimitsSchema = open_object(
    {
        "maxRequestBytes": opt(
            int_(
                {
                    "minimum": 1,
                    "description": "Maximum serialized provider request size in bytes.",
                }
            )
        ),
        "images": opt(ModelImageInputLimitsSchema),
    }
)

# ---------------------------------------------------------------------------
# Types (TS: Static<typeof ...Schema>)
# ---------------------------------------------------------------------------

type ThinkingLevel = Literal["minimal", "low", "medium", "high", "xhigh", "max"]
type ModelThinkingLevel = Literal[
    "off", "minimal", "low", "medium", "high", "xhigh", "max"
]
type ModelInputModality = Literal["text", "image"]
type CacheRetention = Literal["none", "short", "long"]
type ModelPromptCacheRetention = Literal["short", "long"]


class ThinkingLevelMap(TypedDict, total=False):
    """Provider value sent for each thinking level. ``None`` marks a level unsupported."""

    off: str | None
    minimal: str | None
    low: str | None
    medium: str | None
    high: str | None
    xhigh: str | None
    max: str | None


class ModelPromptCache(TypedDict, total=False):
    """Best-effort prompt cache lifetime in seconds for the short and long retention tiers."""

    short: float
    long: float


class ModelCostRates(TypedDict):
    """Costs in USD per million tokens."""

    input: float
    output: float
    cacheRead: float
    cacheWrite: float


class ModelCostTier(ModelCostRates):
    """Request-wide pricing tier, applied when total request input exceeds the threshold."""

    inputTokensAbove: float


class ModelCost(ModelCostRates):
    tiers: NotRequired[list[ModelCostTier]]


class ModelImageResizeOptions(TypedDict, total=False):
    """Cache-safe resize profile applied before a new image enters conversation history."""

    maxWidth: int
    maxHeight: int
    maxBytes: int  # Maximum base64-encoded payload size in bytes.
    jpegQuality: int  # 1-100


class ModelImageInputLimits(TypedDict, total=False):
    resize: ModelImageResizeOptions
    maxPerMessage: int
    maxPerRequest: int


class ModelInputLimits(TypedDict, total=False):
    """Provider input limits and cache-safe preprocessing metadata."""

    maxRequestBytes: int  # Maximum serialized provider request size in bytes.
    images: ModelImageInputLimits

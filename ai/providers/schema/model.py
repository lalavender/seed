"""为模型元数据构建 JSON Schema。Python 类型见 :mod:`ai.types`，schema 与类型由人工保持同步。"""

from collections.abc import Mapping
from typing import Any

from .builders import (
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

"""为模型元数据构建 JSON Schema，并声明匹配的 Python 类型。schema 和类型相邻编写，由人工保持同步。"""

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
# 类型（TS: Static<typeof ...Schema>）
# ---------------------------------------------------------------------------

type ThinkingLevel = Literal["minimal", "low", "medium", "high", "xhigh", "max"]
type ModelThinkingLevel = Literal[
    "off", "minimal", "low", "medium", "high", "xhigh", "max"
]
type ModelInputModality = Literal["text", "image"]
type CacheRetention = Literal["none", "short", "long"]
type ModelPromptCacheRetention = Literal["short", "long"]


class ThinkingLevelMap(TypedDict, total=False):
    """每个 thinking 级别发送给 provider 的值。``None`` 标记该级别不受支持。"""

    off: str | None
    minimal: str | None
    low: str | None
    medium: str | None
    high: str | None
    xhigh: str | None
    max: str | None


class ModelPromptCache(TypedDict, total=False):
    """short 和 long 保留层级的最佳努力 prompt 缓存生命周期（秒）。"""

    short: float
    long: float


class ModelCostRates(TypedDict):
    """每百万 token 的美元成本。"""

    input: float
    output: float
    cacheRead: float
    cacheWrite: float


class ModelCostTier(ModelCostRates):
    """请求级定价层级，在请求总输入超过阈值时应用。"""

    inputTokensAbove: float


class ModelCost(ModelCostRates):
    tiers: NotRequired[list[ModelCostTier]]


class ModelImageResizeOptions(TypedDict, total=False):
    """新图片进入对话历史前应用的缓存安全缩放配置。"""

    maxWidth: int
    maxHeight: int
    maxBytes: int  # base64 编码载荷的最大字节数。
    jpegQuality: int  # 1-100


class ModelImageInputLimits(TypedDict, total=False):
    resize: ModelImageResizeOptions
    maxPerMessage: int
    maxPerRequest: int


class ModelInputLimits(TypedDict, total=False):
    """provider 输入限制和缓存安全预处理元数据。"""

    maxRequestBytes: int  # 序列化 provider 请求的最大字节数。
    images: ModelImageInputLimits

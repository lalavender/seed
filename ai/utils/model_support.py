"""模型目录、操作、成本、溢出判断、provider 环境与错误."""

import json
import math
import os
import re
import time
from collections.abc import Mapping, Sequence
from functools import cache
from importlib.resources import files
from typing import Any, Literal, NamedTuple, TypedDict, TypeGuard, cast

from ..types import (
    AnyModel,
    AssistantImages,
    AssistantMessage,
    ClassifierModel,
    ClassifierResult,
    ImageContent,
    ImageModel,
    Message,
    Model,
    ModelType,
    ProviderEnv,
    TextContent,
    Usage,
)
from .diagnostics import format_thrown_value
from .http import safe_json_stringify
from .text import get_system_message_text

_proc_env_cache: dict[str, str] | None = None


def get_process_env() -> dict[str, str]:
    """进程环境；``os.environ`` 为空时回退到 ``/proc/self/environ``.

    上游在 Bun 编译二进制暴露空 ``process.env`` 时读取 ``/proc/self/environ``（oven-sh/bun#27802）。沙箱化 Python 进程也适用同样的回退，因此保留。
    """
    global _proc_env_cache

    if os.environ:
        return dict(os.environ)
    if _proc_env_cache is None:
        _proc_env_cache = {}
        try:
            with open("/proc/self/environ", "rb") as handle:
                data = handle.read().decode("utf-8", "surrogateescape")
        except OSError:
            return {}
        for entry in data.split("\0"):
            index = entry.find("=")
            if index > 0:
                _proc_env_cache[entry[:index]] = entry[index + 1 :]
    return dict(_proc_env_cache)


def _sandbox_env_value(name: str) -> str | None:
    """``os.environ`` 为空时的单值回退，见 :func:`get_process_env`."""
    return None if os.environ else get_process_env().get(name)


def get_provider_env_value(name: str, env: ProviderEnv | None = None) -> str | None:
    """按 provider 作用域覆盖、进程环境、沙箱回退的顺序解析 provider env 值."""
    return (
        (env or {}).get(name)
        or os.environ.get(name)
        or _sandbox_env_value(name)
        or None
    )


type ModelGroups = dict[str, dict[str, Any]]


class ProviderModels(NamedTuple):
    """一个 provider 的 chat、image、classifier 模型，按 ID 索引."""

    chat: dict[str, Model[Any]]
    image: dict[str, ImageModel[Any]]
    classifier: dict[str, ClassifierModel[Any]]


def _flatten(groups: ModelGroups, model_type: ModelType) -> dict[str, Any]:
    """把按类型分组的模型表摊平成 id 到模型的映射."""
    return {
        model["id"]: model
        for models in groups.values()
        for model in models.values()
        if model.get("type") == model_type
    }


@cache
def load_provider_models(provider_id: str) -> ProviderModels:
    """读取并展平一个内置 provider 的模型目录；结果在进程内缓存."""
    resource = files("ai.providers").joinpath("data", f"{provider_id}.json")
    groups: ModelGroups = json.loads(resource.read_text(encoding="utf-8"))
    return ProviderModels(
        chat=cast("dict[str, Model[Any]]", _flatten(groups, "chat")),
        image=cast("dict[str, ImageModel[Any]]", _flatten(groups, "image")),
        classifier=cast(
            "dict[str, ClassifierModel[Any]]", _flatten(groups, "classifier")
        ),
    )


type ModelsErrorCode = Literal[
    "model_source", "model_validation", "provider", "stream", "auth", "oauth"
]


class ModelsError(Exception):
    """模型注册表抛出的错误；携带机器可读的 ``code``."""

    def __init__(self, code: ModelsErrorCode, message: str, cause: Any = None) -> None:
        """记录错误码与根因，供上层按类别处理."""
        super().__init__(_with_cause_detail(message, cause))
        self.name = "ModelsError"
        self.code = code
        self.cause = cause


def _with_cause_detail(message: str, cause: Any) -> str:
    """调用方只展示 ``error.message``，因此把底层原因保留在其中."""
    if cause is None:
        return message
    detail = format_thrown_value(cause).strip()
    if not detail or detail in message:
        return message
    return f"{message}: {detail}"


def get_model_type(model: AnyModel) -> ModelType:
    """模型的类型。没有 ``type`` 的模型是 chat 模型."""
    model_type = model.get("type")
    return "chat" if model_type is None else model_type


def is_model_type(model: AnyModel, type: ModelType) -> bool:
    """模型是否属于给定类型，包括没有 ``type`` 的旧版 chat 模型."""
    return get_model_type(model) == type


def models_are_equal(a: Mapping[str, Any] | None, b: Mapping[str, Any] | None) -> bool:
    """两个模型是否具有相同的类型、ID 和 provider."""
    if not a or not b:
        return False
    return (
        (a.get("type") or "chat") == (b.get("type") or "chat")
        and a["id"] == b["id"]
        and a["provider"] == b["provider"]
    )


def assert_chat_model(model: AnyModel) -> Model[Any]:
    """断言该模型是 chat 模型；否则抛出带来源信息的错误."""
    if not is_model_type(model, "chat"):
        raise ModelsError(
            "provider", f"Model {model['provider']}/{model['id']} is not a chat model"
        )
    return cast("Model[Any]", model)


def assert_image_model(model: AnyModel) -> ImageModel[Any]:
    """断言该模型是图像模型；否则抛出带来源信息的错误."""
    if not is_model_type(model, "image"):
        raise ModelsError(
            "provider", f"Model {model['provider']}/{model['id']} is not an image model"
        )
    return cast("ImageModel[Any]", model)


def assert_classifier_model(model: AnyModel) -> ClassifierModel[Any]:
    """断言该模型是分类器模型；否则抛出带来源信息的错误."""
    if not is_model_type(model, "classifier"):
        raise ModelsError(
            "provider",
            f"Model {model['provider']}/{model['id']} is not a classifier model",
        )
    return cast("ClassifierModel[Any]", model)


def image_error_result(
    model: ImageModel[Any], error: Any, *, aborted: bool = False
) -> AssistantImages:
    """构造图像生成的错误结果；失败编码进结果而不是抛出."""
    return {
        "api": model["api"],
        "provider": model["provider"],
        "model": model["id"],
        "output": [],
        "stopReason": "aborted" if aborted else "error",
        "errorMessage": _error_message(error),
        "timestamp": int(time.time() * 1000),
    }


def classifier_error_result(
    model: ClassifierModel[Any], error: Any, *, aborted: bool = False
) -> ClassifierResult:
    """构造分类器的错误结果；失败编码进结果而不是抛出."""
    return {
        "api": model["api"],
        "provider": model["provider"],
        "model": model["id"],
        "answers": {},
        "stopReason": "aborted" if aborted else "error",
        "errorMessage": _error_message(error),
        "timestamp": int(time.time() * 1000),
    }


def _error_message(error: Any) -> str:
    """把任意异常收敛成可展示的错误文本."""
    return str(error)


CHARS_PER_TOKEN = 3.5
ESTIMATED_IMAGE_CHARS = 4800


class ContextUsageEstimate(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    # 估算的上下文 token 总数。
    tokens: int
    # 最近适用的 assistant usage 块报告的 token 数。
    usageTokens: int
    # 最近适用的 assistant usage 块之后的估算 token 数。
    trailingTokens: int
    # 提供 usage 的适用消息索引；不存在时为 None。
    lastUsageIndex: int | None


def calculate_context_tokens(usage: Usage) -> int:
    """按 usage 的四项算出上下文占用的 token 数."""
    return usage.get("totalTokens") or (
        usage["input"] + usage["output"] + usage["cacheRead"] + usage["cacheWrite"]
    )


def estimate_text_and_image_content_chars(
    content: str | Sequence[TextContent | ImageContent],
) -> int:
    """估算内容块的字符数；图片按固定折算."""
    if isinstance(content, str):
        return len(content)
    chars = 0
    for block in content:
        chars += (
            len(block["text"]) if block["type"] == "text" else ESTIMATED_IMAGE_CHARS
        )
    return chars


def estimate_text_tokens(text: str) -> int:
    """按字符数估算 token 数；偏保守，宁可高估."""
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def estimate_text_and_image_content_tokens(
    content: str | Sequence[TextContent | ImageContent],
) -> int:
    """估算内容块的 token 数."""
    return math.ceil(estimate_text_and_image_content_chars(content) / CHARS_PER_TOKEN)


def estimate_message_tokens(message: Message) -> int:
    """估算单条消息的 token 数；system 与多模态内容分别处理."""
    chars = 0

    if message["role"] == "system":
        return (
            estimate_text_tokens(get_system_message_text(message))
            + _estimate_tools_tokens(message.get("toolsAdded"))
            + _estimate_tools_tokens(message.get("toolsRemoved"))
        )
    if message["role"] == "user":
        return estimate_text_and_image_content_tokens(message["content"])
    if message["role"] == "toolResult":
        return estimate_text_and_image_content_tokens(message["content"])

    for block in message["content"]:
        if block["type"] == "text":
            chars += len(block["text"])
        elif block["type"] == "thinking":
            chars += len(block["thinking"])
        else:
            chars += len(block["name"]) + len(safe_json_stringify(block["arguments"]))
    return math.ceil(chars / CHARS_PER_TOKEN)


def _get_last_assistant_usage_info(
    messages: Sequence[Message],
) -> tuple[Usage, int] | None:
    """取最近一次 assistant 的 usage 与消息下标；没有时返回 None."""
    latest_prefix_timestamp = float("-inf")
    usage_info: tuple[Usage, int] | None = None

    for index, message in enumerate(messages):
        if message["role"] == "assistant":
            assistant: AssistantMessage = message
            # 此后插入了更新的前缀消息（例如压缩摘要），
            # 因此其 usage 无法描述当前前缀。
            usage_applies_to_prefix = assistant["timestamp"] >= latest_prefix_timestamp
            if (
                usage_applies_to_prefix
                and assistant["stopReason"] != "aborted"
                and assistant["stopReason"] != "error"
                and calculate_context_tokens(assistant["usage"]) > 0
            ):
                usage_info = (assistant["usage"], index)
        latest_prefix_timestamp = max(latest_prefix_timestamp, message["timestamp"])

    return usage_info


def estimate_context_tokens(context: Any) -> ContextUsageEstimate:
    """估算整个上下文的 token 占用；有真实 usage 时以它为准."""
    messages: Sequence[Message] = (
        context["messages"] if isinstance(context, dict) else context
    )
    usage_info = _get_last_assistant_usage_info(messages)
    if usage_info is not None:
        usage_tokens = calculate_context_tokens(usage_info[0])
        trailing_tokens = 0
        for message in messages[usage_info[1] + 1 :]:
            trailing_tokens += estimate_message_tokens(message)
        return {
            "tokens": usage_tokens + trailing_tokens,
            "usageTokens": usage_tokens,
            "trailingTokens": trailing_tokens,
            "lastUsageIndex": usage_info[1],
        }

    tokens = 0
    for message in messages:
        tokens += estimate_message_tokens(message)
    return {
        "tokens": tokens,
        "usageTokens": 0,
        "trailingTokens": tokens,
        "lastUsageIndex": None,
    }


def _estimate_tools_tokens(tools: Sequence[Any] | None) -> int:
    """估算工具定义的 token 占用；无工具时返回 0."""
    if not tools:
        return 0
    return estimate_text_tokens(safe_json_stringify(tools))


OVERFLOW_PATTERNS: Sequence[re.Pattern[str]] = [
    re.compile(
        r"prompt (?:is )?too long", re.IGNORECASE
    ),  # Anthropic 和 z.ai token 溢出
    re.compile(r"prompt exceeds max length", re.IGNORECASE),  # z.ai CN 端点 token 溢出
    re.compile(
        r"request_too_large", re.IGNORECASE
    ),  # Anthropic 请求字节数溢出（HTTP 413）
    re.compile(
        r"input is too long for requested model", re.IGNORECASE
    ),  # Amazon Bedrock 服务
    re.compile(
        r"exceeds the context window", re.IGNORECASE
    ),  # OpenAI（Completions 与 Responses API）
    re.compile(
        r"exceeds (?:the )?(?:model'?s )?maximum context length(?: of [\d,]+ tokens?|\s*\([\d,]+\))",
        re.IGNORECASE,
    ),  # OpenAI 兼容代理（LiteLLM）
    re.compile(r"context window exceeded", re.IGNORECASE),  # LiteLLM 调用前检查
    re.compile(
        r"input token count.*exceeds the maximum", re.IGNORECASE
    ),  # Google（Gemini）服务
    re.compile(r"maximum prompt length is \d+", re.IGNORECASE),  # xAI（Grok）服务
    re.compile(r"reduce the length of the messages", re.IGNORECASE),  # Groq 服务
    re.compile(
        r"maximum context length is \d+ tokens", re.IGNORECASE
    ),  # OpenRouter（大多数后端）
    re.compile(
        r"exceeds (?:the )?maximum allowed input length of [\d,]+ tokens?",
        re.IGNORECASE,
    ),  # OpenRouter/Poolside 服务
    re.compile(
        r"input \(\d+ tokens\) is longer than the model'?s context length \(\d+ tokens\)",
        re.IGNORECASE,
    ),
    re.compile(r"exceeds the limit of \d+", re.IGNORECASE),  # GitHub Copilot 服务
    re.compile(
        r"exceeds the available context size", re.IGNORECASE
    ),  # llama.cpp server 服务端
    re.compile(r"greater than the context length", re.IGNORECASE),  # LM Studio 服务端
    re.compile(r"context window exceeds limit", re.IGNORECASE),  # MiniMax 服务
    re.compile(r"exceeded model token limit", re.IGNORECASE),  # Kimi For Coding 服务
    re.compile(
        r"too large for model with \d+ maximum context length", re.IGNORECASE
    ),  # Mistral 服务
    re.compile(
        r"prompt has [\d,]+ tokens?, but the configured context size is [\d,]+ tokens?",
        re.IGNORECASE,
    ),  # DS4 服务
    re.compile(
        r"model_context_window_exceeded", re.IGNORECASE
    ),  # z.ai 非标准 finish_reason
    re.compile(
        r"prompt too long; exceeded (?:max )?context length", re.IGNORECASE
    ),  # Ollama 显式溢出
    re.compile(
        r"range of input length should be", re.IGNORECASE
    ),  # DashScope / Qwen Token Plan 服务
    re.compile(r"context[_ ]length[_ ]exceeded", re.IGNORECASE),  # 通用回退
    re.compile(r"too many tokens", re.IGNORECASE),  # 通用回退
    re.compile(r"token limit exceeded", re.IGNORECASE),  # 通用回退
    # 不论 provider 或 body 文本，HTTP 413 都表示请求大小溢出。
    # 匹配原始 SDK 错误和 formatProviderError 的前缀，而不是 body 中的状态。
    re.compile(r"^(?:[\w -]+ API error \(413\):|413(?:\s|:|$))", re.IGNORECASE),
]

CEREBRAS_BODYLESS_OVERFLOW_PATTERN = re.compile(
    r"^4(?:00|13)\s*(?:status code)?\s*\(no body\)", re.IGNORECASE
)

# 表示非溢出错误（例如限流、服务器错误）的模式。
NON_OVERFLOW_PATTERNS: Sequence[re.Pattern[str]] = [
    # AWS Bedrock 非溢出错误（来自 formatBedrockError 的人类可读前缀）
    re.compile(r"^(Throttling error|Service unavailable):", re.IGNORECASE),
    re.compile(r"rate limit", re.IGNORECASE),
    re.compile(r"too many requests", re.IGNORECASE),
]


def is_context_overflow(
    message: AssistantMessage, context_window: int | None = None
) -> bool:
    """assistant 消息是否表示上下文溢出错误.

    处理三种情况：

    1. 基于错误的溢出：大多数 provider 返回 ``stopReason`` "error" 并带特定错误消息模式。
    2. 静默溢出：有些 provider 接受溢出请求并成功返回；此时 ``usage.input`` 超过上下文窗口。
    3. length 停止溢出：当输入填满上下文窗口时，Xiaomi MiMo 可能返回 "length" 且输出为零。
    """
    # 情况 1：错误消息模式
    if message["stopReason"] == "error" and message.get("errorMessage"):
        error_message = message.get("errorMessage") or ""
        is_non_overflow = any(
            pattern.search(error_message) for pattern in NON_OVERFLOW_PATTERNS
        )
        if not is_non_overflow:
            if any(pattern.search(error_message) for pattern in OVERFLOW_PATTERNS):
                return True
            if message[
                "provider"
            ] == "cerebras" and CEREBRAS_BODYLESS_OVERFLOW_PATTERN.search(
                error_message
            ):
                return True

    # 情况 2：静默溢出（z.ai 风格）——成功但 usage 超过上下文
    if context_window and message["stopReason"] == "stop":
        input_tokens = message["usage"]["input"] + message["usage"]["cacheRead"]
        if input_tokens > context_window:
            return True

    # 情况 3：length 停止溢出（Xiaomi MiMo 风格）
    if (
        context_window
        and message["stopReason"] == "length"
        and message["usage"]["output"] == 0
    ):
        input_tokens = message["usage"]["input"] + message["usage"]["cacheRead"]
        if input_tokens >= context_window * 0.99:
            return True

    return False


class OpenRouterCostDetails(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    # 通过用户上游 provider 账户计费的总推理成本（如有）。
    upstream_inference_cost: float | None
    # 上游 prompt 处理成本，包括 provider 侧缓存定价。
    upstream_inference_prompt_cost: float
    # 上游 completion 生成成本。
    upstream_inference_completions_cost: float
    # 已包含在 OpenRouter 收取的 ``cost`` 中的计量服务工具成本。
    server_tool_cost: float | None


class OpenRouterUsageAccounting(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    # 向用户 OpenRouter 账户收取的金额。
    cost: float | None
    # OpenRouter 是否使用了用户的上游 provider key。
    is_byok: bool
    cost_details: OpenRouterCostDetails | None


def _is_valid_cost(value: Any) -> TypeGuard[int | float]:
    """判断该值是不是可用的成本数值；布尔与负数都不算."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and value >= 0
        and math.isfinite(value)
    )


def is_open_router_model(model: dict[str, Any]) -> bool:
    """判断该模型是否走 OpenRouter."""
    return model.get("provider") == "openrouter" or "openrouter.ai" in model.get(
        "baseUrl", ""
    )


def apply_open_router_reported_cost(
    usage: Usage, reported: OpenRouterUsageAccounting
) -> None:
    """当响应包含有效计费信息时，用 OpenRouter 收取的成本替换目录总成本."""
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

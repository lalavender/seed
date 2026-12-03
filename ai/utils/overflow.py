"""上下文溢出检测。"""

import re
from collections.abc import Sequence

from ..types import AssistantMessage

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
    """assistant 消息是否表示上下文溢出错误。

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

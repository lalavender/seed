"""上下文溢出检测。"""

import re
from collections.abc import Sequence

from ..types import AssistantMessage

OVERFLOW_PATTERNS: Sequence[re.Pattern[str]] = [
    re.compile(
        r"prompt (?:is )?too long", re.IGNORECASE
    ),  # Anthropic and z.ai token overflow
    re.compile(
        r"prompt exceeds max length", re.IGNORECASE
    ),  # z.ai CN endpoint token overflow
    re.compile(
        r"request_too_large", re.IGNORECASE
    ),  # Anthropic request byte-size overflow (HTTP 413)
    re.compile(
        r"input is too long for requested model", re.IGNORECASE
    ),  # Amazon Bedrock
    re.compile(
        r"exceeds the context window", re.IGNORECASE
    ),  # OpenAI (Completions & Responses API)
    re.compile(
        r"exceeds (?:the )?(?:model'?s )?maximum context length(?: of [\d,]+ tokens?|\s*\([\d,]+\))",
        re.IGNORECASE,
    ),  # OpenAI-compatible proxies (LiteLLM)
    re.compile(r"context window exceeded", re.IGNORECASE),  # LiteLLM pre-call check
    re.compile(
        r"input token count.*exceeds the maximum", re.IGNORECASE
    ),  # Google (Gemini)
    re.compile(r"maximum prompt length is \d+", re.IGNORECASE),  # xAI (Grok)
    re.compile(r"reduce the length of the messages", re.IGNORECASE),  # Groq
    re.compile(
        r"maximum context length is \d+ tokens", re.IGNORECASE
    ),  # OpenRouter (most backends)
    re.compile(
        r"exceeds (?:the )?maximum allowed input length of [\d,]+ tokens?",
        re.IGNORECASE,
    ),  # OpenRouter/Poolside
    re.compile(
        r"input \(\d+ tokens\) is longer than the model'?s context length \(\d+ tokens\)",
        re.IGNORECASE,
    ),
    re.compile(r"exceeds the limit of \d+", re.IGNORECASE),  # GitHub Copilot
    re.compile(
        r"exceeds the available context size", re.IGNORECASE
    ),  # llama.cpp server
    re.compile(r"greater than the context length", re.IGNORECASE),  # LM Studio
    re.compile(r"context window exceeds limit", re.IGNORECASE),  # MiniMax
    re.compile(r"exceeded model token limit", re.IGNORECASE),  # Kimi For Coding
    re.compile(
        r"too large for model with \d+ maximum context length", re.IGNORECASE
    ),  # Mistral
    re.compile(
        r"prompt has [\d,]+ tokens?, but the configured context size is [\d,]+ tokens?",
        re.IGNORECASE,
    ),  # DS4
    re.compile(
        r"model_context_window_exceeded", re.IGNORECASE
    ),  # z.ai non-standard finish_reason
    re.compile(
        r"prompt too long; exceeded (?:max )?context length", re.IGNORECASE
    ),  # Ollama explicit overflow
    re.compile(
        r"range of input length should be", re.IGNORECASE
    ),  # DashScope / Qwen Token Plan
    re.compile(r"context[_ ]length[_ ]exceeded", re.IGNORECASE),  # Generic fallback
    re.compile(r"too many tokens", re.IGNORECASE),  # Generic fallback
    re.compile(r"token limit exceeded", re.IGNORECASE),  # Generic fallback
    # HTTP 413 means request-size overflow regardless of provider or body text.
    # Match raw SDK errors and formatProviderError's prefix, not a status in the body.
    re.compile(r"^(?:[\w -]+ API error \(413\):|413(?:\s|:|$))", re.IGNORECASE),
]

CEREBRAS_BODYLESS_OVERFLOW_PATTERN = re.compile(
    r"^4(?:00|13)\s*(?:status code)?\s*\(no body\)", re.IGNORECASE
)

# Patterns that indicate non-overflow errors (e.g. rate limiting, server errors).
NON_OVERFLOW_PATTERNS: Sequence[re.Pattern[str]] = [
    # AWS Bedrock non-overflow errors (human-readable prefixes from formatBedrockError)
    re.compile(r"^(Throttling error|Service unavailable):", re.IGNORECASE),
    re.compile(r"rate limit", re.IGNORECASE),
    re.compile(r"too many requests", re.IGNORECASE),
]


def is_context_overflow(
    message: AssistantMessage, context_window: int | None = None
) -> bool:
    """Whether an assistant message represents a context overflow error.

    Handles three cases:

    1. Error-based overflow: most providers return ``stopReason`` "error" with a
       specific error message pattern.
    2. Silent overflow: some providers accept overflow requests and return
       successfully; then ``usage.input`` exceeds the context window.
    3. Length-stop overflow: Xiaomi MiMo can return "length" with zero output when
       the input fills the context window.
    """
    # Case 1: error message patterns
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

    # Case 2: silent overflow (z.ai style) - successful but usage exceeds context
    if context_window and message["stopReason"] == "stop":
        input_tokens = message["usage"]["input"] + message["usage"]["cacheRead"]
        if input_tokens > context_window:
            return True

    # Case 3: length-stop overflow (Xiaomi MiMo style)
    if (
        context_window
        and message["stopReason"] == "length"
        and message["usage"]["output"] == 0
    ):
        input_tokens = message["usage"]["input"] + message["usage"]["cacheRead"]
        if input_tokens >= context_window * 0.99:
            return True

    return False


def is_recoverable_length(message: AssistantMessage, desired_max_output: int) -> bool:
    """Whether a length stop ended below the caller's or model's intended output limit."""
    return (
        message["stopReason"] == "length"
        and desired_max_output > 0
        and message["usage"]["output"] < desired_max_output
    )


def get_overflow_patterns() -> list[re.Pattern[str]]:
    """The overflow patterns, for testing purposes."""
    return list(OVERFLOW_PATTERNS)

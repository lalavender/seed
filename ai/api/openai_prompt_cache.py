"""OpenAI prompt cache 辅助函数。"""

OPENAI_PROMPT_CACHE_KEY_MAX_LENGTH = 64


def clamp_open_ai_prompt_cache_key(key: str | None) -> str | None:
    """Truncate a prompt cache key to OpenAI's limit, by code point."""
    if key is None:
        return None
    if len(key) <= OPENAI_PROMPT_CACHE_KEY_MAX_LENGTH:
        return key
    return key[:OPENAI_PROMPT_CACHE_KEY_MAX_LENGTH]


__all__ = ["OPENAI_PROMPT_CACHE_KEY_MAX_LENGTH", "clamp_open_ai_prompt_cache_key"]

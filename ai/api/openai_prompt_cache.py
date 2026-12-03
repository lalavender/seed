"""OpenAI prompt cache 辅助函数。"""

OPENAI_PROMPT_CACHE_KEY_MAX_LENGTH = 64


def clamp_open_ai_prompt_cache_key(key: str | None) -> str | None:
    """按码点把 prompt cache key 截断到 OpenAI 的限制。"""
    if key is None:
        return None
    if len(key) <= OPENAI_PROMPT_CACHE_KEY_MAX_LENGTH:
        return key
    return key[:OPENAI_PROMPT_CACHE_KEY_MAX_LENGTH]


__all__ = ["OPENAI_PROMPT_CACHE_KEY_MAX_LENGTH", "clamp_open_ai_prompt_cache_key"]

"""OpenRouter 的 key 级模型列表。

只实现拉取与解析；模型选择器的刷新接线还没做。
"""

import json
from typing import Any

import httpx

OPENROUTER_MODELS_USER_PATH = "/models/user"


def parse_openrouter_user_models(payload: Any) -> list[dict[str, Any]]:
    """从 ``/models/user`` 响应里取出模型数组。"""
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


async def fetch_openrouter_user_models(
    api_key: str, base_url: str = "https://openrouter.ai/api/v1"
) -> list[dict[str, Any]]:
    """用当前 key 拉取可用的 OpenRouter 模型。"""
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(
            f"{base_url.rstrip('/')}{OPENROUTER_MODELS_USER_PATH}",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        response.raise_for_status()
        return parse_openrouter_user_models(response.json())


def model_from_openrouter(entry: dict[str, Any]) -> dict[str, Any]:
    """把 OpenRouter 模型条目转成 seed 的 chat 模型形状。"""
    limit = entry.get("limit") or {}
    cost = entry.get("cost") or {}
    modalities = entry.get("modalities") or {}
    inputs = [
        item for item in (modalities.get("input") or []) if item in ("text", "image")
    ]
    return {
        "id": entry.get("id") or "",
        "name": entry.get("name") or entry.get("id") or "",
        "api": "openai-completions",
        "baseUrl": "https://openrouter.ai/api/v1",
        "provider": "openrouter",
        "reasoning": bool(entry.get("reasoning")),
        "input": inputs or ["text"],
        "cost": {
            "input": cost.get("input") or 0,
            "output": cost.get("output") or 0,
            "cacheRead": cost.get("cache_read") or 0,
            "cacheWrite": cost.get("cache_write") or 0,
        },
        "contextWindow": limit.get("context") or 0,
        "maxTokens": limit.get("output") or 0,
        "type": "chat",
    }


def cache_openrouter_models(models: list[dict[str, Any]], path: str) -> None:
    """写入 key 级模型缓存。"""
    with open(path, "w", encoding="utf-8") as file:
        json.dump({"models": models}, file, ensure_ascii=False)


def load_cached_openrouter_models(path: str) -> list[dict[str, Any]]:
    """读取缓存；文件缺失或损坏时返回空列表。"""
    try:
        with open(path, encoding="utf-8") as file:
            payload = json.load(file)
    except OSError, ValueError:
        return []
    models = payload.get("models") if isinstance(payload, dict) else None
    return (
        [item for item in models if isinstance(item, dict)]
        if isinstance(models, list)
        else []
    )

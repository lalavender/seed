"""OpenRouter 的 key 级模型列表。

只实现拉取与解析；模型选择器的刷新接线还没做。
"""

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

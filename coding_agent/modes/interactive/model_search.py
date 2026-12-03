"""模型选择器的搜索文本构造。"""

from typing import TypedDict


class ModelSearchItem(TypedDict, total=False):
    id: str
    provider: str
    name: str
    label: str


def get_model_search_text(item: ModelSearchItem) -> str:
    """构造模型列表的模糊搜索文本。"""
    id = item["id"]
    provider = item["provider"]
    name = f" {item['name']}" if item.get("name") else ""
    return f"{id} {provider} {provider}/{id} {provider} {id}{name}"


def get_model_selector_search_text(item: ModelSearchItem) -> str:
    """``/model`` 搜索应让精确的 ``provider`` 前缀优先于代理 provider ID
    （如 ``openrouter/openai/gpt-5``），因此模型 ID 不放在最前面。"""
    id = item["id"]
    provider = item["provider"]
    name = f" {item['name']}" if item.get("name") else ""
    return f"{provider} {provider}/{id} {provider} {id}{name}"

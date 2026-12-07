"""内置 provider 注册表.

具体声明在 :mod:`ai.providers.builtin`；模型目录在 :mod:`ai.utils.model_support`。
"""

from importlib import import_module
from typing import TYPE_CHECKING, Any, cast

from ..types import Api, Model, ProviderStreams

if TYPE_CHECKING:
    from ..model.registry import CreateModelsOptions, Models
from ..utils.model_support import load_provider_models
from .builtin import (
    BUILTIN_PROVIDER_IDS,
    builtin_providers,
)
from .builtin import (
    get_builtin_provider as get_builtin_provider,
)

#: 内置协议实现模块名：自定义 provider 复用内置 api 名时的实现来源。
_BUILTIN_API_MODULES: dict[Api, str] = {
    "anthropic-messages": "anthropic",
    "openai-completions": "openai",
    "openai-responses": "openai",
    "openai-codex-responses": "openai",
    "azure-openai-responses": "openai",
    "google-generative-ai": "google",
    "google-vertex": "google",
    "mistral-conversations": "mistral",
    "bedrock-converse-stream": "bedrock",
    "pi-messages": "pi",
}


def get_builtin_api_implementation(api: Api) -> ProviderStreams | None:
    """按 api id 取内置协议实现；未知 api 返回 ``None``."""
    module_name = _BUILTIN_API_MODULES.get(api)
    if module_name is None:
        return None
    return cast("ProviderStreams", import_module(f"ai.api.{module_name}"))


def get_builtin_providers() -> list[str]:
    """内置 provider 的 ID，按稳定顺序."""
    return list(BUILTIN_PROVIDER_IDS)


def get_builtin_models(provider: str) -> list[Model[Any]]:
    """一个内置 provider 的 chat 模型；未知 provider 返回空列表."""
    return list(load_provider_models(provider).chat.values())


def builtin_models(options: CreateModelsOptions | None = None) -> Models:
    """注册了所有内置 provider 的 ``Models`` 集合."""
    # 延迟到调用时导入，避免仅查询 ID 或模型目录就加载 asyncio 栈。
    from ..model.registry import create_models

    models = create_models(options)
    for provider in builtin_providers():
        models.set_provider(provider)
    return models

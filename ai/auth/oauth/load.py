"""按名称加载 OAuth provider。"""

import importlib
from collections.abc import Awaitable, Callable
from typing import Any, cast

from ..types import OAuthAuth

type OAuthFlowLoaders = dict[str, Callable[..., Any]]

_bundled_loaders: OAuthFlowLoaders | None = None

# module (relative to this package), exported attribute
_FLOWS: dict[str, tuple[str, str]] = {
    "anthropic": (".anthropic", "anthropicOAuth"),
    "openaiCodex": (".openai_codex", "openaiCodexOAuth"),
    "openaiChatGPT": (".openai_chatgpt", "openaiChatGPTOAuth"),
    "githubCopilot": (".github_copilot", "githubCopilotOAuth"),
    "openrouter": (".openrouter", "openRouterOAuth"),
    "kimiCoding": (".kimi_coding", "kimiCodingOAuth"),
    "meta": (".meta", "metaOAuth"),
    "xai": (".xai", "xaiOAuth"),
}


def register_bundled_o_auth_flow_loaders(loaders: OAuthFlowLoaders) -> None:
    """Register statically bundled OAuth flows for standalone binaries."""
    global _bundled_loaders
    _bundled_loaders = loaders


async def _maybe_await(value: Any) -> OAuthAuth:
    if isinstance(value, Awaitable):
        return cast("OAuthAuth", await value)
    return cast("OAuthAuth", value)


async def _load(key: str) -> OAuthAuth:
    if _bundled_loaders is not None:
        return await _maybe_await(_bundled_loaders[key]())
    module_name, attribute = _FLOWS[key]
    module = importlib.import_module(module_name, __package__)
    return cast("OAuthAuth", getattr(module, attribute))


async def load_anthropic_o_auth() -> OAuthAuth:
    return await _load("anthropic")


async def load_open_ai_codex_o_auth() -> OAuthAuth:
    return await _load("openaiCodex")


async def load_open_ai_chat_gpto_auth() -> OAuthAuth:
    return await _load("openaiChatGPT")


async def load_git_hub_copilot_o_auth() -> OAuthAuth:
    return await _load("githubCopilot")


async def load_open_router_o_auth() -> OAuthAuth:
    return await _load("openrouter")


async def load_kimi_coding_o_auth() -> OAuthAuth:
    return await _load("kimiCoding")


async def load_meta_o_auth() -> OAuthAuth:
    return await _load("meta")


async def load_xai_o_auth() -> OAuthAuth:
    return await _load("xai")


async def load_radius_o_auth(options: dict[str, str]) -> OAuthAuth:
    if _bundled_loaders is not None:
        return await _maybe_await(_bundled_loaders["radius"](options))
    module = importlib.import_module(".radius", __package__)
    return cast("OAuthAuth", module.create_radius_o_auth(options))

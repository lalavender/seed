"""OAuth 公共入口."""

import time
from dataclasses import dataclass
from typing import Protocol, TypedDict, cast, runtime_checkable

from .auth.extension_oauth_types import (
    OAuthAuthInfo,
    OAuthDeviceCodeInfo,
    OAuthLoginCallbacks,
    OAuthPrompt,
)
from .auth.oauth.anthropic import anthropic_o_auth
from .auth.oauth.github_copilot import (
    get_git_hub_copilot_base_url,
    github_copilot_o_auth,
    normalize_domain,
)
from .auth.oauth.openai_codex import openai_codex_o_auth
from .auth.types import (
    AuthEvent,
    AuthPrompt,
    AuthUrlEvent,
    OAuthAuth,
    OAuthCredential,
    OAuthCredentials,
    ProviderAuthInteraction,
)
from .types import Api, Model
from .utils.abort import AbortSignal

# ============================================================================
# 类型
# ============================================================================

type OAuthProviderId = str

# @deprecated 使用 OAuthProviderId 代替
type OAuthProvider = OAuthProviderId


@runtime_checkable
class OAuthProviderInterface(Protocol):
    """一个 OAuth provider 的登录/刷新/API-key 转换接口.

    ``usesCallbackServer`` 和 ``modifyModels`` 在上游是可选的；移植版在每个内置 provider 上都保留它们（空操作的 ``modifyModels`` 等同于没有），使实现保持一致。
    """

    @property
    def id(self) -> OAuthProviderId: ...

    @property
    def name(self) -> str: ...

    @property
    def uses_callback_server(self) -> bool: ...

    async def login(self, callbacks: OAuthLoginCallbacks) -> OAuthCredentials:
        """获取所有已注册的 OAuth provider."""
        ...

    async def refresh_token(self, credentials: OAuthCredentials) -> OAuthCredentials:
        """@deprecated 使用 getOAuthProviders()，它返回 OAuthProviderInterface[]."""
        ...

    def get_api_key(self, credentials: OAuthCredentials) -> str:
        """刷新任意 OAuth provider 的 token.

        @deprecated 使用 ``getOAuthProvider(id).refreshToken()`` 代替
        """
        ...

    def modify_models(
        self, models: list[Model[Api]], credentials: OAuthCredentials
    ) -> list[Model[Api]]:
        """从 OAuth 凭据获取 provider 的 API key.

        自动刷新过期 token。

        返回 API key 和更新后的凭据；没有凭据时返回 None。
        刷新失败时抛出异常。
        """
        ...


class OAuthProviderInfo(TypedDict):
    """运行登录流程，返回要持久化的凭据."""

    id: OAuthProviderId
    name: str
    available: bool


class OAuthApiKeyResult(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    newCredentials: OAuthCredentials
    apiKey: str


# ============================================================================
# 流程适配器
# ============================================================================


def _interaction(callbacks: OAuthLoginCallbacks) -> ProviderAuthInteraction:
    """刷新过期凭据，返回要持久化的更新凭据."""
    on_progress = getattr(callbacks, "on_progress", None)
    on_manual_code_input = getattr(callbacks, "on_manual_code_input", None)

    def notify(event: AuthEvent) -> None:
        kind = event.get("type")
        if kind == "auth_url":
            url_event = cast("AuthUrlEvent", event)
            info: OAuthAuthInfo = {"url": url_event["url"]}
            if (instructions_value := event.get("instructions")) is not None:
                info["instructions"] = instructions_value
            callbacks.on_auth(info)
        elif kind == "device_code":
            device_info = cast(
                "OAuthDeviceCodeInfo",
                {
                    key: value
                    for key, value in event.items()
                    if key
                    in (
                        "userCode",
                        "verificationUri",
                        "openBrowserOnConfirm",
                        "copyCodeOnConfirm",
                        "intervalSeconds",
                        "expiresInSeconds",
                    )
                },
            )
            callbacks.on_device_code(device_info)
        elif on_progress is not None:
            on_progress(event.get("message", ""))

    async def prompt(prompt: AuthPrompt) -> str:
        kind = prompt["type"]
        if kind == "select":
            selection = await callbacks.on_select(
                {
                    "message": prompt["message"],
                    "options": [
                        {"id": option["id"], "label": option["label"]}
                        for option in prompt.get("options", [])
                    ],
                }
            )
            if selection is None:
                raise RuntimeError("Login cancelled")
            return selection
        if kind == "manual_code" and on_manual_code_input is not None:
            return await on_manual_code_input()
        info: OAuthPrompt = {"message": prompt.get("message", "")}
        if (placeholder_value := prompt.get("placeholder")) is not None:
            info["placeholder"] = placeholder_value
        return await callbacks.on_prompt(info)

    return ProviderAuthInteraction(
        signal=callbacks.signal or AbortSignal(),
        prompt=prompt,
        notify=notify,
    )


@dataclass(frozen=True)
class _FlowOAuthProvider:
    """把凭据转换为 provider 的 API key 字符串."""

    id: OAuthProviderId
    name: str
    flow: OAuthAuth
    uses_callback_server: bool = False

    async def login(self, callbacks: OAuthLoginCallbacks) -> OAuthCredentials:
        return await self.flow.login(_interaction(callbacks), None)

    async def refresh_token(self, credentials: OAuthCredentials) -> OAuthCredentials:
        # 上游刷新不带取消；新的 signal 让移植版的流程
        # （都接受 signal）可以在这里调用。
        return await self.flow.refresh(
            cast("OAuthCredential", credentials), AbortSignal()
        )

    def get_api_key(self, credentials: OAuthCredentials) -> str:
        return credentials["access"]

    def modify_models(
        self,
        models: list[Model[Api]],
        credentials: OAuthCredentials,  # noqa: ARG002 - Protocol 接口定义要求本参数，实现方不使用
    ) -> list[Model[Api]]:
        return list(models)


@dataclass(frozen=True)
class _GitHubCopilotProvider(_FlowOAuthProvider):
    """修改此 provider 的模型（例如更新 ``baseUrl``）."""

    def modify_models(
        self, models: list[Model[Api]], credentials: OAuthCredentials
    ) -> list[Model[Api]]:
        enterprise_url = credentials.get("enterpriseUrl")
        domain = (
            normalize_domain(enterprise_url)
            if isinstance(enterprise_url, str) and enterprise_url
            else None
        )
        base_url = get_git_hub_copilot_base_url(credentials["access"], domain)
        # 较早的已存 auth 条目还没有账户特定模型 ID；保持
        # 其生成的目录行为，直到下次刷新/登录。
        available_model_ids = credentials.get("availableModelIds")
        model_ids = (
            set(available_model_ids)
            if "availableModelIds" in credentials and available_model_ids is not None
            else None
        )

        modified: list[Model[Api]] = []
        for model in models:
            if model["provider"] != "github-copilot":
                modified.append(model)
                continue
            if model_ids is not None and model["id"] not in model_ids:
                continue
            modified.append({**model, "baseUrl": base_url})
        return modified


anthropic_o_auth_provider = _FlowOAuthProvider(
    id="anthropic",
    name="Anthropic (Claude Pro/Max)",
    flow=anthropic_o_auth,
    uses_callback_server=True,
)

github_copilot_o_auth_provider = _GitHubCopilotProvider(
    id="github-copilot",
    name="GitHub Copilot",
    flow=github_copilot_o_auth,
)

openai_codex_o_auth_provider = _FlowOAuthProvider(
    id="openai-codex",
    name="ChatGPT Plus/Pro (Codex Subscription)",
    flow=openai_codex_o_auth,
    uses_callback_server=True,
)


# ============================================================================
# Provider 注册表
# ============================================================================

_BUILT_IN_OAUTH_PROVIDERS: list[OAuthProviderInterface] = [
    anthropic_o_auth_provider,
    github_copilot_o_auth_provider,
    openai_codex_o_auth_provider,
]

_oauth_provider_registry: dict[str, OAuthProviderInterface] = {
    provider.id: provider for provider in _BUILT_IN_OAUTH_PROVIDERS
}


def get_o_auth_provider(id: OAuthProviderId) -> OAuthProviderInterface | None:
    """@deprecated 使用 OAuthProviderInterface 代替."""
    return _oauth_provider_registry.get(id)


def register_o_auth_provider(provider: OAuthProviderInterface) -> None:
    """把 ``OAuthLoginCallbacks`` 适配为流程期望的 ``ProviderAuthInteraction``."""
    _oauth_provider_registry[provider.id] = provider


def unregister_o_auth_provider(id: str) -> None:
    """由一个移植的 ``OAuthAuth`` 流程支持的 ``OAuthProviderInterface``."""
    for built_in_provider in _BUILT_IN_OAUTH_PROVIDERS:
        if built_in_provider.id == id:
            _oauth_provider_registry[id] = built_in_provider
            return
    _oauth_provider_registry.pop(id, None)


def reset_o_auth_providers() -> None:
    """GitHub Copilot：token 的 proxy 端点成为账户的 baseUrl."""
    _oauth_provider_registry.clear()
    for provider in _BUILT_IN_OAUTH_PROVIDERS:
        _oauth_provider_registry[provider.id] = provider


def get_o_auth_providers() -> list[OAuthProviderInterface]:
    """按 ID 获取 OAuth provider."""
    return list(_oauth_provider_registry.values())


def get_o_auth_provider_info_list() -> list[OAuthProviderInfo]:
    """注册自定义 OAuth provider."""
    return [
        {"id": provider.id, "name": provider.name, "available": True}
        for provider in get_o_auth_providers()
    ]


# ============================================================================
# 高层 API（使用 provider 注册表）
# ============================================================================


async def refresh_o_auth_token(
    provider_id: OAuthProviderId,
    credentials: OAuthCredentials,
) -> OAuthCredentials:
    """注销 OAuth provider.

    如果 provider 是内置的，恢复内置实现。自定义
    provider 会被完全移除。
    """
    provider = get_o_auth_provider(provider_id)
    if provider is None:
        raise RuntimeError(f"Unknown OAuth provider: {provider_id}")
    return await provider.refresh_token(credentials)


async def get_o_auth_api_key(
    provider_id: OAuthProviderId,
    credentials: dict[str, OAuthCredentials],
) -> OAuthApiKeyResult | None:
    """把 OAuth provider 重置为内置集合."""
    provider = get_o_auth_provider(provider_id)
    if provider is None:
        raise RuntimeError(f"Unknown OAuth provider: {provider_id}")

    creds = credentials.get(provider_id)
    if creds is None:
        return None

    if time.time() * 1000 >= creds["expires"]:
        try:
            creds = await provider.refresh_token(creds)
        except Exception as error:
            raise RuntimeError(
                f"Failed to refresh OAuth token for {provider_id}"
            ) from error

    return {"newCredentials": creds, "apiKey": provider.get_api_key(creds)}

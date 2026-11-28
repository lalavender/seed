"""OAuth 公共入口。"""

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
from .utils.abort_signal import AbortSignal

# ============================================================================
# Types
# ============================================================================

type OAuthProviderId = str

# @deprecated Use OAuthProviderId instead
type OAuthProvider = OAuthProviderId


@runtime_checkable
class OAuthProviderInterface(Protocol):
    """A login/refresh/API-key conversion surface for one OAuth provider.

    ``usesCallbackServer`` and ``modifyModels`` are optional upstream; the port
    keeps them on every built-in provider (a no-op ``modifyModels`` is
    equivalent to not having one) so implementations stay uniform.
    """

    @property
    def id(self) -> OAuthProviderId: ...

    @property
    def name(self) -> str: ...

    @property
    def uses_callback_server(self) -> bool: ...

    async def login(self, callbacks: OAuthLoginCallbacks) -> OAuthCredentials:
        """Run the login flow, return credentials to persist."""
        ...

    async def refresh_token(self, credentials: OAuthCredentials) -> OAuthCredentials:
        """Refresh expired credentials, return updated credentials to persist."""
        ...

    def get_api_key(self, credentials: OAuthCredentials) -> str:
        """Convert credentials to the provider's API key string."""
        ...

    def modify_models(
        self, models: list[Model[Api]], credentials: OAuthCredentials
    ) -> list[Model[Api]]:
        """Modify models for this provider (e.g. update ``baseUrl``)."""
        ...


class OAuthProviderInfo(TypedDict):
    """@deprecated Use OAuthProviderInterface instead"""

    id: OAuthProviderId
    name: str
    available: bool


class OAuthApiKeyResult(TypedDict):
    newCredentials: OAuthCredentials
    apiKey: str


# ============================================================================
# Flow adapters
# ============================================================================


def _interaction(callbacks: OAuthLoginCallbacks) -> ProviderAuthInteraction:
    """Adapt ``OAuthLoginCallbacks`` to the ``ProviderAuthInteraction`` flows expect."""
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
    """``OAuthProviderInterface`` backed by one of the ported ``OAuthAuth`` flows."""

    id: OAuthProviderId
    name: str
    flow: OAuthAuth
    uses_callback_server: bool = False

    async def login(self, callbacks: OAuthLoginCallbacks) -> OAuthCredentials:
        return await self.flow.login(_interaction(callbacks), None)

    async def refresh_token(self, credentials: OAuthCredentials) -> OAuthCredentials:
        # Upstream refreshes without cancellation; a fresh signal keeps the port's
        # flows (which all take one) callable from here.
        return await self.flow.refresh(
            cast("OAuthCredential", credentials), AbortSignal()
        )

    def get_api_key(self, credentials: OAuthCredentials) -> str:
        return credentials["access"]

    def modify_models(
        self, models: list[Model[Api]], credentials: OAuthCredentials
    ) -> list[Model[Api]]:
        return list(models)


@dataclass(frozen=True)
class _GitHubCopilotProvider(_FlowOAuthProvider):
    """GitHub Copilot: the token's proxy endpoint becomes the account's baseUrl."""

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
        # Older stored auth entries have no account-specific model IDs yet; keep
        # their generated-catalog behavior until the next refresh/login.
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
# Provider Registry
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
    """Get an OAuth provider by ID."""
    return _oauth_provider_registry.get(id)


def register_o_auth_provider(provider: OAuthProviderInterface) -> None:
    """Register a custom OAuth provider."""
    _oauth_provider_registry[provider.id] = provider


def unregister_o_auth_provider(id: str) -> None:
    """Unregister an OAuth provider.

    If the provider is built-in, restores the built-in implementation. Custom
    providers are removed completely.
    """
    for built_in_provider in _BUILT_IN_OAUTH_PROVIDERS:
        if built_in_provider.id == id:
            _oauth_provider_registry[id] = built_in_provider
            return
    _oauth_provider_registry.pop(id, None)


def reset_o_auth_providers() -> None:
    """Reset OAuth providers to built-ins."""
    _oauth_provider_registry.clear()
    for provider in _BUILT_IN_OAUTH_PROVIDERS:
        _oauth_provider_registry[provider.id] = provider


def get_o_auth_providers() -> list[OAuthProviderInterface]:
    """Get all registered OAuth providers."""
    return list(_oauth_provider_registry.values())


def get_o_auth_provider_info_list() -> list[OAuthProviderInfo]:
    """@deprecated Use getOAuthProviders() which returns OAuthProviderInterface[]"""
    return [
        {"id": provider.id, "name": provider.name, "available": True}
        for provider in get_o_auth_providers()
    ]


# ============================================================================
# High-level API (uses provider registry)
# ============================================================================


async def refresh_o_auth_token(
    provider_id: OAuthProviderId,
    credentials: OAuthCredentials,
) -> OAuthCredentials:
    """Refresh token for any OAuth provider.

    @deprecated Use ``getOAuthProvider(id).refreshToken()`` instead
    """
    provider = get_o_auth_provider(provider_id)
    if provider is None:
        raise RuntimeError(f"Unknown OAuth provider: {provider_id}")
    return await provider.refresh_token(credentials)


async def get_o_auth_api_key(
    provider_id: OAuthProviderId,
    credentials: dict[str, OAuthCredentials],
) -> OAuthApiKeyResult | None:
    """Get API key for a provider from OAuth credentials.

    Automatically refreshes expired tokens.

    Returns the API key and updated credentials, or None if no credentials.
    Raises if the refresh fails.
    """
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

"""从存储、环境和覆盖项解析 provider 凭据。"""

import asyncio
from collections.abc import Callable
from typing import Protocol, TypedDict

from ..types import ProviderEnv
from ..utils.abort import operation_signal, race_with_abort_signal
from ..utils.abort_signal import AbortController, AbortSignal
from ..utils.clock import now_ms
from ..utils.models_error import ModelsError
from .types import (
    ApiKeyAuth,
    ApiKeyCredential,
    AuthContext,
    AuthResult,
    Credential,
    CredentialStore,
    OAuthAuth,
    OAuthCredential,
    ProviderAuth,
)


class ProviderAuthTarget(Protocol):
    """The ``{ id, auth }`` shape every provider exposes."""

    id: str
    auth: ProviderAuth


class AuthResolutionOverrides(TypedDict, total=False):
    apiKey: str
    env: ProviderEnv
    minOAuthValidityMs: int
    signal: AbortSignal


DEFAULT_OAUTH_MINIMUM_VALIDITY_MS = 5 * 60 * 1000
DEFAULT_OAUTH_REFRESH_TIMEOUT_MS = 15_000


def abort_signal_timeout(ms: int) -> AbortSignal:
    """``AbortSignal.timeout(ms)``: a signal that aborts once after ``ms``."""
    controller = AbortController()
    loop = asyncio.get_running_loop()
    handle = loop.call_later(ms / 1000, controller.abort)
    controller.signal.add_event_listener("abort", lambda: handle.cancel(), once=True)
    return controller.signal


async def resolve_provider_auth(
    provider: ProviderAuthTarget,
    credentials: CredentialStore,
    auth_context: AuthContext,
    overrides: AuthResolutionOverrides | None = None,
) -> AuthResult | None:
    """Auth resolution shared by all operations in a ``Models`` collection.

    A stored credential owns the provider: ambient/env is consulted only when
    nothing is stored. No silent env fallback after a failed refresh or for a
    credential type without a matching handler.
    """
    signal = operation_signal(overrides.get("signal") if overrides else None)
    return await race_with_abort_signal(
        _resolve_provider_auth_with_signal(
            provider, credentials, auth_context, overrides, signal
        ),
        signal,
    )


async def _resolve_provider_auth_with_signal(
    provider: ProviderAuthTarget,
    credentials: CredentialStore,
    auth_context: AuthContext,
    overrides: AuthResolutionOverrides | None,
    signal: AbortSignal,
) -> AuthResult | None:
    signal.throw_if_aborted()
    override_env = overrides.get("env") if overrides else None
    request_auth_context = (
        overlay_env_auth_context(auth_context, override_env)
        if override_env
        else auth_context
    )

    override_api_key = overrides.get("apiKey") if overrides else None
    if override_api_key is not None and provider.auth.api_key is not None:
        return await resolve_api_key(
            request_auth_context,
            provider.auth.api_key,
            provider.id,
            {"type": "api_key", "key": override_api_key, "env": override_env}
            if override_env
            else {
                "type": "api_key",
                "key": override_api_key,
            },
            signal,
        )

    stored = await read_credential(credentials, provider.id, signal)
    if stored is not None:
        if stored["type"] == "oauth" and provider.auth.oauth is not None:
            return await resolve_stored_o_auth(
                credentials,
                provider.id,
                provider.auth.oauth,
                stored,
                signal,
                overrides.get("minOAuthValidityMs") if overrides else None,
            )
        if stored["type"] == "api_key" and provider.auth.api_key is not None:
            credential: ApiKeyCredential = dict(stored)  # type: ignore[assignment]
            if override_env:
                credential["env"] = {**(stored.get("env") or {}), **override_env}
            return await resolve_api_key(
                request_auth_context,
                provider.auth.api_key,
                provider.id,
                credential,
                signal,
            )
        return None

    # Ambient (env vars, AWS profiles, ADC files).
    if provider.auth.api_key is None:
        return None
    return await resolve_api_key(
        request_auth_context, provider.auth.api_key, provider.id, None, signal
    )


def overlay_env_auth_context(base: AuthContext, env: ProviderEnv) -> AuthContext:
    """An auth context whose ``env`` prefers the provider-scoped overrides."""

    class _OverlayAuthContext(AuthContext):
        async def env(self, name: str) -> str | None:
            return env.get(name) or await base.env(name)

        async def file_exists(self, path: str) -> bool:
            return await base.file_exists(path)

    return _OverlayAuthContext()


async def refresh_stored_o_auth_credential(
    credentials: CredentialStore,
    provider_id: str,
    oauth: OAuthAuth,
    needs_refresh: Callable[[OAuthCredential], bool],
    signal: AbortSignal,
) -> OAuthCredential | None:
    """Refresh a stored OAuth credential under the credential-store lock and persist it.

    ``needsRefresh`` is re-checked under the lock, so concurrent callers and
    processes refresh only once.

    ``signal`` cancels only the wait for the lock. Once a refresh starts, the
    provider may already have rotated the refresh token, so the refresh and its
    persistence ignore ``signal`` and are bounded only by a timeout. Otherwise a
    cancelled caller could discard the only valid refresh token.
    """
    post: Credential | None = None
    lock_wait = AbortController()

    def cancel_lock_wait() -> None:
        lock_wait.abort(signal.reason)

    signal.add_event_listener("abort", cancel_lock_wait, once=True)
    if signal.aborted:
        cancel_lock_wait()

    async def apply(current: Credential | None) -> Credential | None:
        signal.remove_event_listener("abort", cancel_lock_wait)
        signal.throw_if_aborted()
        if current is None or current["type"] != "oauth":
            return None  # logged out meanwhile
        if not needs_refresh(current):
            return None  # another process/request refreshed
        try:
            return await oauth.refresh(
                current, abort_signal_timeout(DEFAULT_OAUTH_REFRESH_TIMEOUT_MS)
            )
        except Exception as error:
            raise ModelsError(
                "oauth", f"OAuth refresh failed for {provider_id}", error
            ) from error

    try:
        post = await credentials.modify(
            provider_id, apply, {"signal": lock_wait.signal}
        )
    except ModelsError:
        raise
    except Exception as error:
        signal.throw_if_aborted()
        raise ModelsError(
            "auth", f"Credential store modify failed for {provider_id}", error
        ) from error
    finally:
        signal.remove_event_listener("abort", cancel_lock_wait)

    return post if post is not None and post["type"] == "oauth" else None


async def resolve_stored_o_auth(
    credentials: CredentialStore,
    provider_id: str,
    oauth: OAuthAuth,
    stored: OAuthCredential,
    signal: AbortSignal,
    min_o_auth_validity_ms: int | None = None,
) -> AuthResult | None:
    """OAuth resolution with double-checked locking: tokens with less than five
    minutes remaining are refreshed through :func:`refreshStoredOAuthCredential`."""
    minimum_validity_ms = max(
        DEFAULT_OAUTH_MINIMUM_VALIDITY_MS, min_o_auth_validity_ms or 0
    )

    def expires_soon(credential: OAuthCredential) -> bool:
        return now_ms() + minimum_validity_ms >= credential["expires"]

    credential = stored
    if expires_soon(credential):
        # Optimistic check said expired; the authoritative check runs under the lock.
        post = await refresh_stored_o_auth_credential(
            credentials, provider_id, oauth, expires_soon, signal
        )
        if post is None:
            return None  # logged out meanwhile
        credential = post
        # The normal five-minute window triggers a refresh but does not impose a
        # provider contract. Explicit callers (such as bearer-token export) do
        # require the requested minimum after the refresh.
        if min_o_auth_validity_ms is not None and expires_soon(credential):
            raise ModelsError(
                "oauth",
                f"OAuth refresh returned a token that expires too soon for {provider_id}",
            )

    try:
        return {"auth": await oauth.to_auth(credential), "source": "OAuth"}
    except Exception as error:
        raise ModelsError(
            "oauth", f"OAuth auth derivation failed for {provider_id}", error
        ) from error


async def resolve_api_key(
    auth_context: AuthContext,
    api_key: ApiKeyAuth,
    provider_id: str,
    credential: ApiKeyCredential | None,
    signal: AbortSignal,
) -> AuthResult | None:
    if api_key.resolve is None:
        return None
    try:
        result: AuthResult | None = await api_key.resolve(
            {"ctx": auth_context, "credential": credential, "signal": signal}
            if credential is not None
            else {"ctx": auth_context, "signal": signal}
        )
        return result
    except Exception as error:
        raise ModelsError(
            "auth", f"API key auth failed for provider {provider_id}", error
        ) from error


async def read_credential(
    credentials: CredentialStore,
    provider_id: str,
    signal: AbortSignal,
) -> Credential | None:
    try:
        return await credentials.read(provider_id, {"signal": signal})
    except Exception as error:
        raise ModelsError(
            "auth", f"Credential store read failed for {provider_id}", error
        ) from error

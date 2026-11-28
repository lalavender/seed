"""认证辅助函数。"""

from collections.abc import Awaitable, Callable, Sequence
from typing import Any, NotRequired, TypedDict

from ..utils.abort_signal import AbortSignal
from .types import (
    ApiKeyAuth,
    ApiKeyAuthInput,
    ApiKeyCredential,
    AuthResult,
    LoginOptions,
    OAuthAuth,
    OAuthCredential,
    ProviderAuthInteraction,
)


def env_api_key_auth(name: str, env_vars: Sequence[str]) -> ApiKeyAuth:
    """Standard api-key auth: a stored credential key wins, otherwise the first set env var.

    Includes a ``login`` that prompts for the key. Providers with non-standard
    resolution (provider env, ambient files, IAM) write their own ``ApiKeyAuth``.
    """

    async def login(interaction: ProviderAuthInteraction) -> ApiKeyCredential:
        interaction.signal.throw_if_aborted()
        key = await interaction.prompt({"type": "secret", "message": f"Enter {name}"})
        interaction.signal.throw_if_aborted()
        return {"type": "api_key", "key": key}

    async def resolve(input: ApiKeyAuthInput) -> AuthResult | None:
        signal = input["signal"]
        signal.throw_if_aborted()
        credential = input.get("credential")
        credential_key = credential.get("key") if credential is not None else None
        if credential is not None and credential_key:
            result: AuthResult = {
                "auth": {"apiKey": credential_key},
                "source": "stored credential",
            }
            if (env_value := credential.get("env")) is not None:
                result["env"] = env_value
            return result
        for env_var in env_vars:
            value = await input["ctx"].env(env_var)
            signal.throw_if_aborted()
            if value:
                return {"auth": {"apiKey": value}, "source": env_var}
        return None

    return ApiKeyAuth(name=name, resolve=resolve, login=login)


class LazyOAuthInput(TypedDict):
    """Arguments to :func:`lazyOAuth`."""

    name: str
    # Loads the real flow. Usually a ``load*OAuth`` coroutine function from
    # ``ai.auth.oauth.load``, which defers the provider module import.
    load: Callable[[], Awaitable[OAuthAuth]]
    isSubscription: NotRequired[bool]
    loginLabel: NotRequired[str]


def lazy_o_auth(input: LazyOAuthInput) -> OAuthAuth:
    """Wrap a dynamically imported ``OAuthAuth`` so providers can advertise OAuth.

    The flow loads on the first ``login``/``refresh``/``toAuth`` call and is then
    reused. Only a *successful* load is cached: a failed or cancelled load leaves
    the cache empty, so the next call retries instead of replaying the error.

    The cache deliberately holds the loaded ``OAuthAuth`` rather than the loading
    ``asyncio.Task``. A cached task binds to whichever event loop was running at
    first use, and providers are module-level singletons that outlive any single
    loop. Re-loading is cheap regardless -- ``importlib`` already memoizes modules
    in ``sys.modules``.
    """
    loaded: OAuthAuth | None = None

    async def resolve() -> OAuthAuth:
        nonlocal loaded
        if loaded is None:
            loaded = await input["load"]()
        return loaded

    async def login(
        interaction: ProviderAuthInteraction, options: LoginOptions | None = None
    ) -> OAuthCredential:
        return await (await resolve()).login(interaction, options)

    async def refresh(
        credential: OAuthCredential, signal: AbortSignal
    ) -> OAuthCredential:
        return await (await resolve()).refresh(credential, signal)

    async def to_auth(credential: OAuthCredential) -> Any:
        return await (await resolve()).to_auth(credential)

    return OAuthAuth(
        name=input["name"],
        login=login,
        refresh=refresh,
        to_auth=to_auth,
        is_subscription=input.get("isSubscription"),
        login_label=input.get("loginLabel"),
    )

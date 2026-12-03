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
    """标准 api-key 鉴权：已存凭据中的 key 优先，否则使用第一个已设置的环境变量。

    包含提示输入 key 的 ``login``。解析方式非标准的 provider（provider env、ambient 文件、IAM）会编写自己的 ``ApiKeyAuth``。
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
    """传给 :func:`lazyOAuth` 的参数。"""

    name: str
    # 加载真实流程。通常是 ``ai.auth.oauth.load`` 中的 ``load*OAuth``
    # 协程函数，它会延迟 provider 模块导入。
    load: Callable[[], Awaitable[OAuthAuth]]
    isSubscription: NotRequired[bool]
    loginLabel: NotRequired[str]


def lazy_o_auth(input: LazyOAuthInput) -> OAuthAuth:
    """包装动态导入的 ``OAuthAuth``，让 provider 可以声明 OAuth。

    首次 ``login``/``refresh``/``toAuth`` 调用时加载流程，之后复用。只有*成功*的加载会被缓存：失败或取消的加载会让缓存保持为空，因此下一次调用会重试而不是重放错误。

    缓存刻意保存加载后的 ``OAuthAuth`` 而不是加载中的 ``asyncio.Task``。任务会绑定首次使用时的 event loop，而 provider 是模块级单例，生命周期超过任何单个 loop。重新加载成本很低——``importlib`` 已经把模块缓存在 ``sys.modules`` 中。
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

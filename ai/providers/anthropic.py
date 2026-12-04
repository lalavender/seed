"""Anthropic 鉴权：API key、OAuth token 与工作负载身份联合。"""

from ..auth.types import (
    ApiKeyAuth,
    ApiKeyAuthInput,
    ApiKeyCredential,
    AuthResult,
    ProviderAuthInteraction,
)
from ..env_api_keys import (
    ANTHROPIC_API_KEY_ENV,
    ANTHROPIC_AUTH_TOKEN_ENV,
    ANTHROPIC_FEDERATION_RULE_ID_ENV,
    ANTHROPIC_IDENTITY_TOKEN_FILE_ENV,
    ANTHROPIC_OAUTH_TOKEN_ENV,
    ANTHROPIC_ORGANIZATION_ID_ENV,
    ANTHROPIC_SERVICE_ACCOUNT_ID_ENV,
    ANTHROPIC_WORKSPACE_ID_ENV,
)
from ..types import ProviderEnv


def anthropic_api_key_auth() -> ApiKeyAuth:
    async def login(interaction: ProviderAuthInteraction) -> ApiKeyCredential:
        interaction.signal.throw_if_aborted()
        key = await interaction.prompt(
            {"type": "secret", "message": "Enter Anthropic API key"}
        )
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

        auth_token = await input["ctx"].env(ANTHROPIC_AUTH_TOKEN_ENV)
        signal.throw_if_aborted()
        if auth_token:
            return {
                "auth": {"headers": {"Authorization": f"Bearer {auth_token}"}},
                "source": ANTHROPIC_AUTH_TOKEN_ENV,
            }

        for env_var in (ANTHROPIC_OAUTH_TOKEN_ENV, ANTHROPIC_API_KEY_ENV):
            api_key = await input["ctx"].env(env_var)
            signal.throw_if_aborted()
            if api_key:
                return {"auth": {"apiKey": api_key}, "source": env_var}

        # 工作负载身份联合：Anthropic SDK 用 identity token 换取短期
        # access token 并自行刷新。放在最后，使 key 和 ANTHROPIC_AUTH_TOKEN
        # 仍然优先。这些 ID 是 provider 配置而不是鉴权，因此
        # 通过 ``env`` 传递。
        federation: ProviderEnv = {}
        for env_var in (
            ANTHROPIC_FEDERATION_RULE_ID_ENV,
            ANTHROPIC_ORGANIZATION_ID_ENV,
            ANTHROPIC_IDENTITY_TOKEN_FILE_ENV,
        ):
            value = await input["ctx"].env(env_var)
            signal.throw_if_aborted()
            if not value:
                return None
            federation[env_var] = value
        for env_var in (
            ANTHROPIC_SERVICE_ACCOUNT_ID_ENV,
            ANTHROPIC_WORKSPACE_ID_ENV,
        ):
            value = await input["ctx"].env(env_var)
            signal.throw_if_aborted()
            if value:
                federation[env_var] = value
        return {
            "auth": {},
            "env": federation,
            "source": "workload identity federation",
        }

    return ApiKeyAuth(name="Anthropic API key", login=login, resolve=resolve)

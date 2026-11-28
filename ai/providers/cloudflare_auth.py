"""Cloudflare provider 认证辅助函数。"""

from typing import Any, Literal

from ..auth.types import (
    ApiKeyAuth,
    ApiKeyAuthInput,
    ApiKeyCredential,
    AuthContext,
    AuthResult,
    ProviderAuthInteraction,
)
from ..types import ProviderEnv

CLOUDFLARE_API_KEY = "CLOUDFLARE_API_KEY"
CLOUDFLARE_ACCOUNT_ID = "CLOUDFLARE_ACCOUNT_ID"
CLOUDFLARE_GATEWAY_ID = "CLOUDFLARE_GATEWAY_ID"

type CloudflareAuthKind = Literal["workers-ai", "ai-gateway"]


async def resolve_value(
    name: str,
    ctx: AuthContext,
    credential: ApiKeyCredential | None,
    signal: Any,
) -> str | None:
    """Per-field merge: prefer the credential value, fall back to ambient env."""
    from_credential: str | None = None
    if credential is not None:
        from_credential = (
            credential.get("key")
            if name == CLOUDFLARE_API_KEY
            else (credential.get("env") or {}).get(name)
        )
    if from_credential is not None:
        return from_credential
    signal.throw_if_aborted()
    value = await ctx.env(name)
    signal.throw_if_aborted()
    return value


async def resolve_cloudflare_env(
    kind: CloudflareAuthKind,
    ctx: AuthContext,
    credential: ApiKeyCredential | None,
    signal: Any,
) -> dict[str, Any] | None:
    api_key = await resolve_value(CLOUDFLARE_API_KEY, ctx, credential, signal)
    account_id = await resolve_value(CLOUDFLARE_ACCOUNT_ID, ctx, credential, signal)
    gateway_id = (
        await resolve_value(CLOUDFLARE_GATEWAY_ID, ctx, credential, signal)
        if kind == "ai-gateway"
        else None
    )
    if not api_key or not account_id or (kind == "ai-gateway" and not gateway_id):
        return None
    env: ProviderEnv = {CLOUDFLARE_ACCOUNT_ID: account_id}
    if gateway_id:
        env[CLOUDFLARE_GATEWAY_ID] = gateway_id
    return {
        "apiKey": api_key,
        "env": env,
        "source": "stored credential" if credential is not None else CLOUDFLARE_API_KEY,
    }


def cloudflare_workers_ai_auth() -> ApiKeyAuth:
    async def login(interaction: ProviderAuthInteraction) -> ApiKeyCredential:
        key = await interaction.prompt(
            {"type": "secret", "message": "Enter Cloudflare API key"}
        )
        account_id = await interaction.prompt(
            {"type": "text", "message": "Enter Cloudflare account ID"}
        )
        return {
            "type": "api_key",
            "key": key,
            "env": {CLOUDFLARE_ACCOUNT_ID: account_id},
        }

    async def resolve(input: ApiKeyAuthInput) -> AuthResult | None:
        resolved = await resolve_cloudflare_env(
            "workers-ai", input["ctx"], input.get("credential"), input["signal"]
        )
        if resolved is None:
            return None
        return {
            "auth": {"apiKey": resolved["apiKey"]},
            "env": resolved["env"],
            "source": resolved["source"],
        }

    return ApiKeyAuth(name="Cloudflare API key", login=login, resolve=resolve)


def cloudflare_ai_gateway_auth() -> ApiKeyAuth:
    async def login(interaction: ProviderAuthInteraction) -> ApiKeyCredential:
        key = await interaction.prompt(
            {"type": "secret", "message": "Enter Cloudflare API key"}
        )
        account_id = await interaction.prompt(
            {"type": "text", "message": "Enter Cloudflare account ID"}
        )
        gateway_id = await interaction.prompt(
            {"type": "text", "message": "Enter Cloudflare AI Gateway ID"}
        )
        return {
            "type": "api_key",
            "key": key,
            "env": {
                CLOUDFLARE_ACCOUNT_ID: account_id,
                CLOUDFLARE_GATEWAY_ID: gateway_id,
            },
        }

    async def resolve(input: ApiKeyAuthInput) -> AuthResult | None:
        resolved = await resolve_cloudflare_env(
            "ai-gateway", input["ctx"], input.get("credential"), input["signal"]
        )
        if resolved is None:
            return None
        return {
            "auth": {
                "headers": {
                    "cf-aig-authorization": f"Bearer {resolved['apiKey']}",
                    "Authorization": None,
                    "x-api-key": None,
                }
            },
            "env": resolved["env"],
            "source": resolved["source"],
        }

    return ApiKeyAuth(name="Cloudflare API key", login=login, resolve=resolve)

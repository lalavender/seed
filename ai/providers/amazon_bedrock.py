"""Amazon Bedrock 鉴权：bearer token 或 AWS 默认凭据链。"""

from ..auth.types import (
    ApiKeyAuth,
    ApiKeyAuthInput,
    ApiKeyCredential,
    AuthResult,
    ProviderAuthInteraction,
)


def bedrock_auth() -> ApiKeyAuth:
    """Bedrock 接受 bearer token 或 AWS 默认凭据链。"""

    async def login(interaction: ProviderAuthInteraction) -> ApiKeyCredential:
        interaction.signal.throw_if_aborted()
        method = await interaction.prompt(
            {
                "type": "select",
                "message": "Select Amazon Bedrock authentication method:",
                "options": [
                    {"id": "bearer-token", "label": "Bearer token"},
                    {"id": "aws-profile", "label": "AWS profile"},
                    {
                        "id": "credential-chain",
                        "label": "Existing AWS credential chain",
                    },
                ],
            }
        )
        interaction.signal.throw_if_aborted()
        if method == "bearer-token":
            return {
                "type": "api_key",
                "key": await interaction.prompt(
                    {"type": "secret", "message": "Enter Amazon Bedrock bearer token"}
                ),
            }
        interaction.notify(
            {
                "type": "info",
                "message": (
                    "Amazon Bedrock supports AWS profiles, IAM credentials, and "
                    "role-based credentials."
                ),
                "links": [
                    {
                        "label": "AWS credential provider chain",
                        "url": "https://docs.aws.amazon.com/sdkref/latest/guide/standardized-credentials.html",
                    }
                ],
            }
        )
        if method == "aws-profile":
            return {
                "type": "api_key",
                "env": {
                    "AWS_PROFILE": await interaction.prompt(
                        {"type": "text", "message": "Enter AWS profile name"}
                    )
                },
            }
        if method != "credential-chain":
            raise RuntimeError(f"Unknown Amazon Bedrock auth method: {method}")
        await interaction.prompt(
            {
                "type": "text",
                "message": "Configure AWS credentials, then press Enter to continue",
            }
        )
        return {"type": "api_key"}

    async def resolve(input: ApiKeyAuthInput) -> AuthResult | None:
        signal = input["signal"]
        ctx = input["ctx"]
        credential = input.get("credential")

        async def env(name: str) -> str | None:
            signal.throw_if_aborted()
            value = await ctx.env(name)
            signal.throw_if_aborted()
            return value

        credential_key = credential.get("key") if credential is not None else None
        if credential is not None and credential_key:
            result: AuthResult = {
                "auth": {"apiKey": credential_key},
                "source": "stored credential",
            }
            if (env_value := credential.get("env")) is not None:
                result["env"] = env_value
            return result
        if await env("AWS_BEARER_TOKEN_BEDROCK"):
            return {"auth": {}, "source": "AWS_BEARER_TOKEN_BEDROCK"}
        credential_env = (credential or {}).get("env") or {}
        profile = credential_env.get("AWS_PROFILE") or await env("AWS_PROFILE")
        if profile:
            result: AuthResult = {
                "auth": {},
                "source": "stored credential"
                if credential_env.get("AWS_PROFILE")
                else "AWS_PROFILE",
            }
            credential_env = credential.get("env") if credential is not None else None
            if credential_env is not None:
                result["env"] = credential_env
            return result
        if await env("AWS_ACCESS_KEY_ID") and await env("AWS_SECRET_ACCESS_KEY"):
            return {"auth": {}, "source": "AWS access keys"}
        if await env("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI"):
            return {"auth": {}, "source": "ECS task role"}
        if await env("AWS_CONTAINER_CREDENTIALS_FULL_URI"):
            return {"auth": {}, "source": "ECS task role"}
        if await env("AWS_WEB_IDENTITY_TOKEN_FILE"):
            return {"auth": {}, "source": "web identity token"}
        return None

    return ApiKeyAuth(
        name="AWS credentials or bearer token", login=login, resolve=resolve
    )

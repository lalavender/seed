"""Amazon Bedrock provider 定义。"""

import json
from pathlib import Path

from ..api import as_streams, bedrock_converse_stream
from ..auth.types import (
    ApiKeyAuth,
    ApiKeyAuthInput,
    ApiKeyCredential,
    AuthResult,
    ProviderAuth,
    ProviderAuthInteraction,
)
from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)
from ..model.models import CreateProviderOptions, Provider, create_provider

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "amazon-bedrock.json").read_text(encoding="utf-8")
)

AMAZON_BEDROCK_MODELS = flatten_chat_model_catalog("amazon-bedrock", _values)
AMAZON_BEDROCK_IMAGE_MODELS = flatten_image_model_catalog("amazon-bedrock", _values)
AMAZON_BEDROCK_CLASSIFIER_MODELS = flatten_classifier_model_catalog(
    "amazon-bedrock", _values
)


def bedrock_auth() -> ApiKeyAuth:
    """Bedrock accepts a bearer token or the AWS default credential chain."""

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
            result = {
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


def amazon_bedrock_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="amazon-bedrock",
            name="Amazon Bedrock",
            auth=ProviderAuth(api_key=bedrock_auth()),
            models=list(AMAZON_BEDROCK_MODELS.values()),
            api=as_streams(bedrock_converse_stream),
        )
    )


__all__ = ["amazon_bedrock_provider", "bedrock_auth"]

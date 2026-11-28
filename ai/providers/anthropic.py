"""Anthropic provider 定义。"""

import json
from pathlib import Path

from ..api import anthropic_messages, as_streams
from ..auth.helpers import lazy_o_auth
from ..auth.oauth.load import load_anthropic_o_auth
from ..auth.types import (
    ApiKeyAuth,
    ApiKeyAuthInput,
    ApiKeyCredential,
    AuthResult,
    ProviderAuth,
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
from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)
from ..model.models import CreateProviderOptions, Provider, create_provider
from ..types import ProviderEnv

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "anthropic.json").read_text(encoding="utf-8")
)

ANTHROPIC_MODELS = flatten_chat_model_catalog("anthropic", _values)
ANTHROPIC_IMAGE_MODELS = flatten_image_model_catalog("anthropic", _values)
ANTHROPIC_CLASSIFIER_MODELS = flatten_classifier_model_catalog("anthropic", _values)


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

        # Workload identity federation: the Anthropic SDK exchanges the identity
        # token for a short-lived access token and refreshes it itself. Last in
        # line so keys and ANTHROPIC_AUTH_TOKEN keep winning. The ids are provider
        # config rather than auth, so they travel in ``env``.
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


def anthropic_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="anthropic",
            name="Anthropic",
            base_url="https://api.anthropic.com",
            auth=ProviderAuth(
                api_key=anthropic_api_key_auth(),
                oauth=lazy_o_auth(
                    {
                        "name": "Anthropic (Claude Pro/Max)",
                        "isSubscription": True,
                        "load": load_anthropic_o_auth,
                    }
                ),
            ),
            models=list(ANTHROPIC_MODELS.values()),
            api=as_streams(anthropic_messages),
        )
    )

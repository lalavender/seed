"""Google Vertex provider 定义。"""

import json
from pathlib import Path

from ..api import as_streams, google_vertex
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
from ..types import ProviderEnv

VERTEX_ADC_PATH = "~/.config/gcloud/application_default_credentials.json"


_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "google-vertex.json").read_text(encoding="utf-8")
)

GOOGLE_VERTEX_MODELS = flatten_chat_model_catalog("google-vertex", _values)
GOOGLE_VERTEX_IMAGE_MODELS = flatten_image_model_catalog("google-vertex", _values)
GOOGLE_VERTEX_CLASSIFIER_MODELS = flatten_classifier_model_catalog(
    "google-vertex", _values
)


def vertex_auth() -> ApiKeyAuth:
    """Vertex accepts an explicit API key or Application Default Credentials."""

    async def login(interaction: ProviderAuthInteraction) -> ApiKeyCredential:
        interaction.signal.throw_if_aborted()
        method = await interaction.prompt(
            {
                "type": "select",
                "message": "Select Google Vertex AI authentication method:",
                "options": [
                    {"id": "api-key", "label": "Google Cloud API key"},
                    {"id": "adc", "label": "Application Default Credentials"},
                    {
                        "id": "service-account",
                        "label": "Service account credentials file",
                    },
                ],
            }
        )
        interaction.signal.throw_if_aborted()
        if method == "api-key":
            return {
                "type": "api_key",
                "key": await interaction.prompt(
                    {"type": "secret", "message": "Enter Google Cloud API key"}
                ),
            }
        if method not in ("adc", "service-account"):
            raise RuntimeError(f"Unknown Google Vertex AI auth method: {method}")
        interaction.notify(
            {
                "type": "info",
                "message": (
                    "Run `gcloud auth application-default login`, then provide the "
                    "project and location."
                    if method == "adc"
                    else "Provide a service account credentials file, project, and location."
                ),
                "links": [
                    {
                        "label": "Application Default Credentials",
                        "url": "https://cloud.google.com/docs/authentication/provide-credentials-adc",
                    }
                ],
            }
        )
        project = await interaction.prompt(
            {"type": "text", "message": "Enter Google Cloud project ID"}
        )
        location = await interaction.prompt(
            {"type": "text", "message": "Enter Google Cloud location"}
        )
        credentials_path = (
            await interaction.prompt(
                {
                    "type": "text",
                    "message": "Enter service account credentials file path",
                }
            )
            if method == "service-account"
            else None
        )
        credentials: ApiKeyCredential = {"type": "api_key"}
        env: ProviderEnv = {
            "GOOGLE_CLOUD_PROJECT": project,
            "GOOGLE_CLOUD_LOCATION": location,
        }
        if credentials_path:
            env["GOOGLE_APPLICATION_CREDENTIALS"] = credentials_path
        credentials["env"] = env
        return credentials

    async def resolve(input: ApiKeyAuthInput) -> AuthResult | None:
        signal = input["signal"]
        ctx = input["ctx"]
        credential = input.get("credential")

        async def env(name: str) -> str | None:
            signal.throw_if_aborted()
            value = await ctx.env(name)
            signal.throw_if_aborted()
            return value

        key = (credential or {}).get("key") or await env("GOOGLE_CLOUD_API_KEY")
        if key:
            return {
                "auth": {"apiKey": key},
                "source": "stored credential"
                if credential is not None and credential.get("key")
                else "GOOGLE_CLOUD_API_KEY",
            }

        credential_env = (credential or {}).get("env") or {}
        adc_path = credential_env.get("GOOGLE_APPLICATION_CREDENTIALS") or await env(
            "GOOGLE_APPLICATION_CREDENTIALS"
        )
        signal.throw_if_aborted()
        has_credentials = await ctx.file_exists(adc_path or VERTEX_ADC_PATH)
        signal.throw_if_aborted()
        project = (
            credential_env.get("GOOGLE_CLOUD_PROJECT")
            or await env("GOOGLE_CLOUD_PROJECT")
            or await env("GCLOUD_PROJECT")
        )
        location = credential_env.get("GOOGLE_CLOUD_LOCATION") or await env(
            "GOOGLE_CLOUD_LOCATION"
        )
        if has_credentials and project and location:
            result: AuthResult = {
                "auth": {},
                "source": "stored credential"
                if credential is not None
                else "gcloud application default credentials",
            }
            credential_env = credential.get("env") if credential is not None else None
            if credential_env is not None:
                result["env"] = credential_env
            return result
        return None

    return ApiKeyAuth(name="Google Cloud credentials", login=login, resolve=resolve)


def google_vertex_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="google-vertex",
            name="Google Vertex AI",
            auth=ProviderAuth(api_key=vertex_auth()),
            models=list(GOOGLE_VERTEX_MODELS.values()),
            api=as_streams(google_vertex),
        )
    )

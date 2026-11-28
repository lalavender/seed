"""The Radius gateway publishes its catalog at ``/v1/config``; an OAuth credential
may embed a cached copy, which the provider restores before any network access.
"""

import json
from typing import Any, TypedDict, cast

from ..auth.types import OAuthCredential
from ..providers.model_schema import ThinkingLevelMap
from ..types import Model, ProviderId
from ..utils.abort_signal import AbortSignal
from ..utils.http import request as http_request

DEFAULT_RADIUS_GATEWAY = "https://radius.pi.dev"
MAX_ERROR_BODY_CHARS = 512


class RadiusGatewayModel(TypedDict, total=False):
    id: str
    name: str
    reasoning: bool
    thinkingLevelMap: ThinkingLevelMap
    input: list[str]
    cost: dict[str, Any]
    contextWindow: int
    maxTokens: int


class RadiusGatewayConfig(TypedDict):
    baseUrl: str
    models: list[RadiusGatewayModel]


class RadiusOAuthCredential(OAuthCredential, total=False):
    gatewayConfig: RadiusGatewayConfig


def _is_radius_gateway_model(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    return (
        isinstance(value.get("id"), str)
        and isinstance(value.get("name"), str)
        and isinstance(value.get("reasoning"), bool)
        and isinstance(value.get("input"), list)
        and isinstance(value.get("cost"), dict)
        and isinstance(value.get("contextWindow"), int)
        and isinstance(value.get("maxTokens"), int)
    )


def sanitize_radius_gateway_config(config: Any) -> RadiusGatewayConfig | None:
    if not isinstance(config, dict):
        return None
    base_url = config.get("baseUrl")
    models = config.get("models")
    if not isinstance(base_url, str) or not isinstance(models, list):
        return None
    return cast(
        "RadiusGatewayConfig",
        {
            "baseUrl": base_url,
            "models": [
                dict(model) for model in models if _is_radius_gateway_model(model)
            ],
        },
    )


def normalize_radius_gateway_url(value: str) -> str:
    with_scheme = (
        value if value.startswith(("http://", "https://")) else f"https://{value}"
    )
    return with_scheme.rstrip("/")


def get_radius_credential_config(
    credential: OAuthCredential | None,
) -> RadiusGatewayConfig | None:
    if credential is None:
        return None
    return sanitize_radius_gateway_config(
        cast("RadiusOAuthCredential", credential).get("gatewayConfig")
    )


def get_radius_models_from_config(
    provider_id: ProviderId, config: RadiusGatewayConfig
) -> list[Model[Any]]:
    return [
        cast(
            "Model[Any]",
            {
                **model,
                "api": "pi-messages",
                "provider": provider_id,
                "baseUrl": config["baseUrl"],
            },
        )
        for model in config["models"]
    ]


def get_radius_models(
    provider_id: ProviderId, credential: OAuthCredential | None
) -> list[Model[Any]]:
    config = get_radius_credential_config(credential)
    return (
        get_radius_models_from_config(provider_id, config) if config is not None else []
    )


def _truncate_http_body(body: str) -> str:
    trimmed = body.strip()
    return (
        f"{trimmed[:MAX_ERROR_BODY_CHARS]}…"
        if len(trimmed) > MAX_ERROR_BODY_CHARS
        else trimmed
    )


async def load_radius_gateway_config(
    gateway: str, api_key: str | None = None, signal: AbortSignal | None = None
) -> RadiusGatewayConfig:
    headers = {"accept": "application/json"}
    if api_key:
        headers["authorization"] = f"Bearer {api_key}"
    response = await http_request(
        "GET", f"{gateway}/v1/config", headers=headers, signal=signal
    )
    if not response.ok:
        raise RuntimeError(
            f"Could not load Radius config from {gateway}: {response.status}: "
            f"{_truncate_http_body(response.text)}"
        )
    try:
        body = json.loads(response.text) if response.text else None
    except ValueError:
        body = None
    config = sanitize_radius_gateway_config(body)
    if config is None:
        raise RuntimeError(f"Invalid Radius config from {gateway}")
    return config

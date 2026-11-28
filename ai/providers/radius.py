"""Radius gateway provider with a persisted, dynamically refreshed catalog."""

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from ..api import as_streams, pi_messages
from ..auth.helpers import env_api_key_auth, lazy_o_auth
from ..auth.oauth.load import load_radius_o_auth
from ..auth.types import OAuthCredential, ProviderAuth
from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)
from ..model.models import Provider, RefreshModelsContext
from ..types import (
    Model,
)
from .radius_config import (
    DEFAULT_RADIUS_GATEWAY,
    RadiusGatewayConfig,
    get_radius_models,
    get_radius_models_from_config,
    load_radius_gateway_config,
    normalize_radius_gateway_url,
)

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "radius.json").read_text(encoding="utf-8")
)

RADIUS_MODELS = flatten_chat_model_catalog("radius", _values)
RADIUS_IMAGE_MODELS = flatten_image_model_catalog("radius", _values)
RADIUS_CLASSIFIER_MODELS = flatten_classifier_model_catalog("radius", _values)


@dataclass
class RadiusProviderOptions:
    id: str | None = None
    name: str | None = None
    gateway: str | None = None


def radius_provider(options: RadiusProviderOptions | None = None) -> Provider:
    options = options or RadiusProviderOptions()
    id = options.id or "radius"
    name = options.name or "Radius"
    gateway = normalize_radius_gateway_url(options.gateway or DEFAULT_RADIUS_GATEWAY)
    baseline_models: list[Model[Any]] = (
        [
            cast("Model[Any]", {**model, "provider": id})
            for model in RADIUS_MODELS.values()
        ]
        if gateway == normalize_radius_gateway_url(DEFAULT_RADIUS_GATEWAY)
        else []
    )
    dynamic_models: list[Model[Any]] = get_radius_models(id, None)
    streams = as_streams(pi_messages)

    def current_models() -> list[Model[Any]]:
        merged = list(baseline_models)
        for model in dynamic_models:
            index = next(
                (
                    position
                    for position, entry in enumerate(merged)
                    if entry["id"] == model["id"]
                ),
                -1,
            )
            if index >= 0:
                merged[index] = model
            else:
                merged.append(model)
        return merged

    async def refresh_models(context: RefreshModelsContext) -> None:
        nonlocal dynamic_models
        stored = context.get("stored")
        if stored is not None:
            restored = [
                cast("Model[Any]", model)
                for model in stored["models"]
                if model["provider"] == id
            ]

            def update_restored() -> None:
                nonlocal dynamic_models
                dynamic_models = restored

            published = await context["publish"]({"update": update_restored})
            if not published:
                return

        credential = context.get("credential")
        # Import catalogs cached by the pre-ModelsStore Radius implementation.
        if (
            stored is None
            and credential is not None
            and credential.get("type") == "oauth"
        ):
            legacy = get_radius_models(id, cast("OAuthCredential", credential))
            if legacy:

                def update_legacy() -> None:
                    nonlocal dynamic_models
                    dynamic_models = legacy

                published_legacy = await context["publish"](
                    {
                        "persist": {
                            "models": cast("list[Any]", legacy),
                            "checkedAt": int(time.time() * 1000),
                        },
                        "update": update_legacy,
                    }
                )
                if not published_legacy:
                    return

        if not context.get("allowNetwork") or context["signal"].aborted:
            return
        api_key = (
            cast("OAuthCredential", credential)["access"]
            if credential is not None and credential.get("type") == "oauth"
            else cast("Any", credential or {}).get("key")
        )
        config: RadiusGatewayConfig = await load_radius_gateway_config(
            gateway, api_key, context["signal"]
        )
        if context["signal"].aborted:
            return
        refreshed = get_radius_models_from_config(id, config)

        def update_refreshed() -> None:
            nonlocal dynamic_models
            dynamic_models = refreshed

        await context["publish"](
            {
                "persist": {
                    "models": cast("list[Any]", refreshed),
                    "checkedAt": int(time.time() * 1000),
                },
                "update": update_refreshed,
            }
        )

    return Provider(
        id=id,
        name=name,
        auth=ProviderAuth(
            api_key=env_api_key_auth("Radius API key", ["RADIUS_API_KEY"]),
            oauth=lazy_o_auth(
                {
                    "name": name,
                    "load": lambda: load_radius_o_auth(
                        {"name": name, "gateway": gateway}
                    ),
                }
            ),
        ),
        get_models=lambda: current_models(),
        refresh_models=refresh_models,
        stream=lambda model, context, stream_options: streams.stream(
            model, context, stream_options
        ),
        stream_simple=lambda model, context, stream_options: streams.stream_simple(
            model, context, stream_options
        ),
    )

"""Vercel AI Gateway provider 定义。"""

import json
from pathlib import Path

from ..api import anthropic_messages, as_streams, typesafe_system_one
from ..auth.helpers import env_api_key_auth
from ..auth.types import ProviderAuth
from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)
from ..model.models import CreateProviderOptions, Provider, create_provider

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "vercel-ai-gateway.json").read_text(
        encoding="utf-8"
    )
)

VERCEL_AI_GATEWAY_MODELS = flatten_chat_model_catalog("vercel-ai-gateway", _values)
VERCEL_AI_GATEWAY_IMAGE_MODELS = flatten_image_model_catalog(
    "vercel-ai-gateway", _values
)
VERCEL_AI_GATEWAY_CLASSIFIER_MODELS = flatten_classifier_model_catalog(
    "vercel-ai-gateway", _values
)


def vercel_ai_gateway_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="vercel-ai-gateway",
            name="Vercel AI Gateway",
            base_url="https://ai-gateway.vercel.sh",
            auth=ProviderAuth(
                api_key=env_api_key_auth(
                    "Vercel AI Gateway API key", ["AI_GATEWAY_API_KEY"]
                )
            ),
            models=[
                *VERCEL_AI_GATEWAY_MODELS.values(),
                *VERCEL_AI_GATEWAY_CLASSIFIER_MODELS.values(),
            ],
            api=as_streams(anthropic_messages),
            # AI Gateway serves TypeSafe's System One protocol at /typesafe/v1/systemone.
            classifiers={"typesafe-system-one": typesafe_system_one},
        )
    )

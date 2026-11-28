"""Mistral provider 定义。"""

import json
from pathlib import Path

from ..api import as_streams, mistral_conversations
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
    (Path(__file__).parent / "data" / "mistral.json").read_text(encoding="utf-8")
)

MISTRAL_MODELS = flatten_chat_model_catalog("mistral", _values)
MISTRAL_IMAGE_MODELS = flatten_image_model_catalog("mistral", _values)
MISTRAL_CLASSIFIER_MODELS = flatten_classifier_model_catalog("mistral", _values)


def mistral_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="mistral",
            name="Mistral",
            base_url="https://api.mistral.ai",
            auth=ProviderAuth(
                api_key=env_api_key_auth("Mistral API key", ["MISTRAL_API_KEY"])
            ),
            models=list(MISTRAL_MODELS.values()),
            api=as_streams(mistral_conversations),
        )
    )


__all__ = ["mistral_provider"]

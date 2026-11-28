"""Xiaomi provider 定义。"""

import json
from pathlib import Path

from ..api import as_streams, openai_completions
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
    (Path(__file__).parent / "data" / "xiaomi.json").read_text(encoding="utf-8")
)

XIAOMI_MODELS = flatten_chat_model_catalog("xiaomi", _values)
XIAOMI_IMAGE_MODELS = flatten_image_model_catalog("xiaomi", _values)
XIAOMI_CLASSIFIER_MODELS = flatten_classifier_model_catalog("xiaomi", _values)


def xiaomi_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="xiaomi",
            name="Xiaomi",
            base_url="https://api.xiaomimimo.com/v1",
            auth=ProviderAuth(
                api_key=env_api_key_auth("Xiaomi API key", ["XIAOMI_API_KEY"])
            ),
            models=list(XIAOMI_MODELS.values()),
            api=as_streams(openai_completions),
        )
    )

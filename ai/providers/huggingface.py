"""Hugging Face provider 定义。"""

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
    (Path(__file__).parent / "data" / "huggingface.json").read_text(encoding="utf-8")
)

HUGGINGFACE_MODELS = flatten_chat_model_catalog("huggingface", _values)
HUGGINGFACE_IMAGE_MODELS = flatten_image_model_catalog("huggingface", _values)
HUGGINGFACE_CLASSIFIER_MODELS = flatten_classifier_model_catalog("huggingface", _values)


def huggingface_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="huggingface",
            name="Hugging Face",
            base_url="https://router.huggingface.co/v1",
            auth=ProviderAuth(
                api_key=env_api_key_auth("Hugging Face token", ["HF_TOKEN"])
            ),
            models=list(HUGGINGFACE_MODELS.values()),
            api=as_streams(openai_completions),
        )
    )

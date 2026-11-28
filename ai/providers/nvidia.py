"""NVIDIA provider 定义。"""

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
    (Path(__file__).parent / "data" / "nvidia.json").read_text(encoding="utf-8")
)

NVIDIA_MODELS = flatten_chat_model_catalog("nvidia", _values)
NVIDIA_IMAGE_MODELS = flatten_image_model_catalog("nvidia", _values)
NVIDIA_CLASSIFIER_MODELS = flatten_classifier_model_catalog("nvidia", _values)


def nvidia_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="nvidia",
            name="NVIDIA",
            base_url="https://integrate.api.nvidia.com/v1",
            auth=ProviderAuth(
                api_key=env_api_key_auth("NVIDIA API key", ["NVIDIA_API_KEY"])
            ),
            models=list(NVIDIA_MODELS.values()),
            api=as_streams(openai_completions),
        )
    )

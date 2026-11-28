"""Groq provider 定义。"""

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
    (Path(__file__).parent / "data" / "groq.json").read_text(encoding="utf-8")
)

GROQ_MODELS = flatten_chat_model_catalog("groq", _values)
GROQ_IMAGE_MODELS = flatten_image_model_catalog("groq", _values)
GROQ_CLASSIFIER_MODELS = flatten_classifier_model_catalog("groq", _values)


def groq_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="groq",
            name="Groq",
            base_url="https://api.groq.com/openai/v1",
            auth=ProviderAuth(
                api_key=env_api_key_auth("Groq API key", ["GROQ_API_KEY"])
            ),
            models=list(GROQ_MODELS.values()),
            api=as_streams(openai_completions),
        )
    )

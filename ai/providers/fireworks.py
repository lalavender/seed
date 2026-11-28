"""Fireworks provider 定义。"""

import json
from pathlib import Path

from ..api import anthropic_messages, as_streams, openai_completions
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
    (Path(__file__).parent / "data" / "fireworks.json").read_text(encoding="utf-8")
)

FIREWORKS_MODELS = flatten_chat_model_catalog("fireworks", _values)
FIREWORKS_IMAGE_MODELS = flatten_image_model_catalog("fireworks", _values)
FIREWORKS_CLASSIFIER_MODELS = flatten_classifier_model_catalog("fireworks", _values)


def fireworks_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="fireworks",
            name="Fireworks",
            base_url="https://api.fireworks.ai/inference",
            auth=ProviderAuth(
                api_key=env_api_key_auth("Fireworks API key", ["FIREWORKS_API_KEY"])
            ),
            models=list(FIREWORKS_MODELS.values()),
            api={
                "anthropic-messages": as_streams(anthropic_messages),
                "openai-completions": as_streams(openai_completions),
            },
        )
    )

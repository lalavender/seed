"""MiniMax provider 定义。"""

import json
from pathlib import Path

from ..api import anthropic_messages, as_streams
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
    (Path(__file__).parent / "data" / "minimax.json").read_text(encoding="utf-8")
)

MINIMAX_MODELS = flatten_chat_model_catalog("minimax", _values)
MINIMAX_IMAGE_MODELS = flatten_image_model_catalog("minimax", _values)
MINIMAX_CLASSIFIER_MODELS = flatten_classifier_model_catalog("minimax", _values)


def minimax_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="minimax",
            name="MiniMax",
            base_url="https://api.minimax.io/anthropic",
            auth=ProviderAuth(
                api_key=env_api_key_auth("MiniMax API key", ["MINIMAX_API_KEY"])
            ),
            models=list(MINIMAX_MODELS.values()),
            api=as_streams(anthropic_messages),
        )
    )


__all__ = ["minimax_provider"]

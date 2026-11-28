"""MiniMax CN provider 定义。"""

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
    (Path(__file__).parent / "data" / "minimax-cn.json").read_text(encoding="utf-8")
)

MINIMAX_CN_MODELS = flatten_chat_model_catalog("minimax-cn", _values)
MINIMAX_CN_IMAGE_MODELS = flatten_image_model_catalog("minimax-cn", _values)
MINIMAX_CN_CLASSIFIER_MODELS = flatten_classifier_model_catalog("minimax-cn", _values)


def minimax_cn_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="minimax-cn",
            name="MiniMax CN",
            base_url="https://api.minimaxi.com/anthropic",
            auth=ProviderAuth(
                api_key=env_api_key_auth("MiniMax CN API key", ["MINIMAX_CN_API_KEY"])
            ),
            models=list(MINIMAX_CN_MODELS.values()),
            api=as_streams(anthropic_messages),
        )
    )


__all__ = ["minimax_cn_provider"]

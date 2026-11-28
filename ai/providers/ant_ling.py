"""Ant Ling provider 定义。"""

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
    (Path(__file__).parent / "data" / "ant-ling.json").read_text(encoding="utf-8")
)

ANT_LING_MODELS = flatten_chat_model_catalog("ant-ling", _values)
ANT_LING_IMAGE_MODELS = flatten_image_model_catalog("ant-ling", _values)
ANT_LING_CLASSIFIER_MODELS = flatten_classifier_model_catalog("ant-ling", _values)


def ant_ling_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="ant-ling",
            name="Ant Ling",
            base_url="https://api.ant-ling.com/v1",
            auth=ProviderAuth(
                api_key=env_api_key_auth("Ant Ling API key", ["ANT_LING_API_KEY"])
            ),
            models=list(ANT_LING_MODELS.values()),
            api=as_streams(openai_completions),
        )
    )

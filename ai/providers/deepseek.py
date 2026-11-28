"""DeepSeek provider 定义。"""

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
    (Path(__file__).parent / "data" / "deepseek.json").read_text(encoding="utf-8")
)

DEEPSEEK_MODELS = flatten_chat_model_catalog("deepseek", _values)
DEEPSEEK_IMAGE_MODELS = flatten_image_model_catalog("deepseek", _values)
DEEPSEEK_CLASSIFIER_MODELS = flatten_classifier_model_catalog("deepseek", _values)


def deepseek_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="deepseek",
            name="DeepSeek",
            base_url="https://api.deepseek.com",
            auth=ProviderAuth(
                api_key=env_api_key_auth("DeepSeek API key", ["DEEPSEEK_API_KEY"])
            ),
            models=list(DEEPSEEK_MODELS.values()),
            api=as_streams(openai_completions),
        )
    )

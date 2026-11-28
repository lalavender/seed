"""Moonshot AI CN provider 定义。"""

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
    (Path(__file__).parent / "data" / "moonshotai-cn.json").read_text(encoding="utf-8")
)

MOONSHOTAI_CN_MODELS = flatten_chat_model_catalog("moonshotai-cn", _values)
MOONSHOTAI_CN_IMAGE_MODELS = flatten_image_model_catalog("moonshotai-cn", _values)
MOONSHOTAI_CN_CLASSIFIER_MODELS = flatten_classifier_model_catalog(
    "moonshotai-cn", _values
)


def moonshotai_cn_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="moonshotai-cn",
            name="Moonshot AI CN",
            base_url="https://api.moonshot.cn/v1",
            auth=ProviderAuth(
                api_key=env_api_key_auth("Moonshot AI API key", ["MOONSHOT_API_KEY"])
            ),
            models=list(MOONSHOTAI_CN_MODELS.values()),
            api=as_streams(openai_completions),
        )
    )

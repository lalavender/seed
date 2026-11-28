"""Together provider 定义。"""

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
    (Path(__file__).parent / "data" / "together.json").read_text(encoding="utf-8")
)

TOGETHER_MODELS = flatten_chat_model_catalog("together", _values)
TOGETHER_IMAGE_MODELS = flatten_image_model_catalog("together", _values)
TOGETHER_CLASSIFIER_MODELS = flatten_classifier_model_catalog("together", _values)


def together_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="together",
            name="Together",
            base_url="https://api.together.ai/v1",
            auth=ProviderAuth(
                api_key=env_api_key_auth("Together API key", ["TOGETHER_API_KEY"])
            ),
            models=list(TOGETHER_MODELS.values()),
            api=as_streams(openai_completions),
        )
    )

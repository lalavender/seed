"""Z.AI provider 定义。"""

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
    (Path(__file__).parent / "data" / "zai.json").read_text(encoding="utf-8")
)

ZAI_MODELS = flatten_chat_model_catalog("zai", _values)
ZAI_IMAGE_MODELS = flatten_image_model_catalog("zai", _values)
ZAI_CLASSIFIER_MODELS = flatten_classifier_model_catalog("zai", _values)


def zai_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="zai",
            name="Z.AI",
            base_url="https://api.z.ai/api/coding/paas/v4",
            auth=ProviderAuth(
                api_key=env_api_key_auth("Z.AI API key", ["ZAI_API_KEY"])
            ),
            models=list(ZAI_MODELS.values()),
            api=as_streams(openai_completions),
        )
    )

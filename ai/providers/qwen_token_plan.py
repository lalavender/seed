"""Qwen Token Plan provider 定义。"""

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
    (Path(__file__).parent / "data" / "qwen-token-plan.json").read_text(
        encoding="utf-8"
    )
)

QWEN_TOKEN_PLAN_MODELS = flatten_chat_model_catalog("qwen-token-plan", _values)
QWEN_TOKEN_PLAN_IMAGE_MODELS = flatten_image_model_catalog("qwen-token-plan", _values)
QWEN_TOKEN_PLAN_CLASSIFIER_MODELS = flatten_classifier_model_catalog(
    "qwen-token-plan", _values
)


def qwen_token_plan_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="qwen-token-plan",
            name="Qwen Token Plan",
            base_url="https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
            auth=ProviderAuth(
                api_key=env_api_key_auth(
                    "Qwen Token Plan API key", ["QWEN_TOKEN_PLAN_API_KEY"]
                )
            ),
            models=list(QWEN_TOKEN_PLAN_MODELS.values()),
            api=as_streams(openai_completions),
        )
    )

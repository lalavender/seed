"""Qwen Token Plan Individual provider 定义。"""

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
    (Path(__file__).parent / "data" / "qwen-token-plan-individual.json").read_text(
        encoding="utf-8"
    )
)

QWEN_TOKEN_PLAN_INDIVIDUAL_MODELS = flatten_chat_model_catalog(
    "qwen-token-plan-individual", _values
)
QWEN_TOKEN_PLAN_INDIVIDUAL_IMAGE_MODELS = flatten_image_model_catalog(
    "qwen-token-plan-individual", _values
)
QWEN_TOKEN_PLAN_INDIVIDUAL_CLASSIFIER_MODELS = flatten_classifier_model_catalog(
    "qwen-token-plan-individual", _values
)


def qwen_token_plan_individual_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="qwen-token-plan-individual",
            name="Qwen Token Plan Individual",
            base_url="https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
            auth=ProviderAuth(
                api_key=env_api_key_auth(
                    "Qwen Token Plan Individual API key", ["QWEN_TOKEN_PLAN_API_KEY"]
                )
            ),
            models=list(QWEN_TOKEN_PLAN_INDIVIDUAL_MODELS.values()),
            api=as_streams(openai_completions),
        )
    )

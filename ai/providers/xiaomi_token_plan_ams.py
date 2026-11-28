"""Xiaomi Token Plan AMS provider 定义。"""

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
    (Path(__file__).parent / "data" / "xiaomi-token-plan-ams.json").read_text(
        encoding="utf-8"
    )
)

XIAOMI_TOKEN_PLAN_AMS_MODELS = flatten_chat_model_catalog(
    "xiaomi-token-plan-ams", _values
)
XIAOMI_TOKEN_PLAN_AMS_IMAGE_MODELS = flatten_image_model_catalog(
    "xiaomi-token-plan-ams", _values
)
XIAOMI_TOKEN_PLAN_AMS_CLASSIFIER_MODELS = flatten_classifier_model_catalog(
    "xiaomi-token-plan-ams", _values
)


def xiaomi_token_plan_ams_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="xiaomi-token-plan-ams",
            name="Xiaomi Token Plan AMS",
            base_url="https://token-plan-ams.xiaomimimo.com/v1",
            auth=ProviderAuth(
                api_key=env_api_key_auth(
                    "Xiaomi Token Plan AMS API key", ["XIAOMI_TOKEN_PLAN_AMS_API_KEY"]
                )
            ),
            models=list(XIAOMI_TOKEN_PLAN_AMS_MODELS.values()),
            api=as_streams(openai_completions),
        )
    )

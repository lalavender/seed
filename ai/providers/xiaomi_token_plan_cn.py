"""Xiaomi Token Plan CN provider 定义。"""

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
    (Path(__file__).parent / "data" / "xiaomi-token-plan-cn.json").read_text(
        encoding="utf-8"
    )
)

XIAOMI_TOKEN_PLAN_CN_MODELS = flatten_chat_model_catalog(
    "xiaomi-token-plan-cn", _values
)
XIAOMI_TOKEN_PLAN_CN_IMAGE_MODELS = flatten_image_model_catalog(
    "xiaomi-token-plan-cn", _values
)
XIAOMI_TOKEN_PLAN_CN_CLASSIFIER_MODELS = flatten_classifier_model_catalog(
    "xiaomi-token-plan-cn", _values
)


def xiaomi_token_plan_cn_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="xiaomi-token-plan-cn",
            name="Xiaomi Token Plan CN",
            base_url="https://token-plan-cn.xiaomimimo.com/v1",
            auth=ProviderAuth(
                api_key=env_api_key_auth(
                    "Xiaomi Token Plan CN API key", ["XIAOMI_TOKEN_PLAN_CN_API_KEY"]
                )
            ),
            models=list(XIAOMI_TOKEN_PLAN_CN_MODELS.values()),
            api=as_streams(openai_completions),
        )
    )

"""Generated model catalog for ``qwen-token-plan-individual-cn``."""

import json
from pathlib import Path

from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "qwen-token-plan-individual-cn.json").read_text(
        encoding="utf-8"
    )
)

QWEN_TOKEN_PLAN_INDIVIDUAL_CN_MODELS = flatten_chat_model_catalog(
    "qwen-token-plan-individual-cn", _values
)
QWEN_TOKEN_PLAN_INDIVIDUAL_CN_IMAGE_MODELS = flatten_image_model_catalog(
    "qwen-token-plan-individual-cn", _values
)
QWEN_TOKEN_PLAN_INDIVIDUAL_CN_CLASSIFIER_MODELS = flatten_classifier_model_catalog(
    "qwen-token-plan-individual-cn", _values
)

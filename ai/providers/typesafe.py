"""TypeSafe provider 定义。"""

import json
from pathlib import Path

from ..api import typesafe_system_one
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
    (Path(__file__).parent / "data" / "typesafe.json").read_text(encoding="utf-8")
)

TYPESAFE_MODELS = flatten_chat_model_catalog("typesafe", _values)
TYPESAFE_IMAGE_MODELS = flatten_image_model_catalog("typesafe", _values)
TYPESAFE_CLASSIFIER_MODELS = flatten_classifier_model_catalog("typesafe", _values)


def typesafe_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="typesafe",
            name="TypeSafe",
            auth=ProviderAuth(
                api_key=env_api_key_auth("TypeSafe API key", ["TYPESAFE_API_KEY"])
            ),
            models=list(TYPESAFE_CLASSIFIER_MODELS.values()),
            classifiers={"typesafe-system-one": typesafe_system_one},
        )
    )

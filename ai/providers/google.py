"""Google Generative AI provider 定义。"""

import json
from pathlib import Path

from ..api import as_streams, google_generative_ai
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
    (Path(__file__).parent / "data" / "google.json").read_text(encoding="utf-8")
)

GOOGLE_MODELS = flatten_chat_model_catalog("google", _values)
GOOGLE_IMAGE_MODELS = flatten_image_model_catalog("google", _values)
GOOGLE_CLASSIFIER_MODELS = flatten_classifier_model_catalog("google", _values)


def google_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="google",
            name="Google",
            base_url="https://generativelanguage.googleapis.com/v1beta",
            auth=ProviderAuth(
                api_key=env_api_key_auth("Gemini API key", ["GEMINI_API_KEY"])
            ),
            models=list(GOOGLE_MODELS.values()),
            api=as_streams(google_generative_ai),
        )
    )

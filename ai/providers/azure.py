"""Azure OpenAI provider 定义。"""

import json
from pathlib import Path

from ..api import as_streams, azure_openai_responses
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
    (Path(__file__).parent / "data" / "azure.json").read_text(encoding="utf-8")
)

AZURE_MODELS = flatten_chat_model_catalog("azure", _values)
AZURE_IMAGE_MODELS = flatten_image_model_catalog("azure", _values)
AZURE_CLASSIFIER_MODELS = flatten_classifier_model_catalog("azure", _values)


def azure_open_ai_responses_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="azure",
            name="Azure OpenAI",
            auth=ProviderAuth(
                api_key=env_api_key_auth(
                    "Azure OpenAI API key", ["AZURE_OPENAI_API_KEY"]
                )
            ),
            models=list(AZURE_MODELS.values()),
            api=as_streams(azure_openai_responses),
        )
    )

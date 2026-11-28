"""OpenAI provider 定义。"""

import json
from pathlib import Path

from ..api import as_streams, openai_responses
from ..auth.helpers import env_api_key_auth, lazy_o_auth
from ..auth.oauth.load import load_open_ai_chat_gpto_auth
from ..auth.types import ProviderAuth
from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)
from ..model.models import CreateProviderOptions, Provider, create_provider

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "openai.json").read_text(encoding="utf-8")
)

OPENAI_MODELS = flatten_chat_model_catalog("openai", _values)
OPENAI_IMAGE_MODELS = flatten_image_model_catalog("openai", _values)
OPENAI_CLASSIFIER_MODELS = flatten_classifier_model_catalog("openai", _values)


def openai_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="openai",
            name="OpenAI",
            base_url="https://api.openai.com/v1",
            auth=ProviderAuth(
                api_key=env_api_key_auth("OpenAI API key", ["OPENAI_API_KEY"]),
                oauth=lazy_o_auth(
                    {
                        "name": "OpenAI (ChatGPT subscription)",
                        "isSubscription": True,
                        "loginLabel": "Sign in with ChatGPT",
                        "load": load_open_ai_chat_gpto_auth,
                    }
                ),
            ),
            models=list(OPENAI_MODELS.values()),
            api=as_streams(openai_responses),
        )
    )

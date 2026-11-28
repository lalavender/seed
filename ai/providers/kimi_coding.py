"""Kimi Coding provider 定义。"""

import json
from pathlib import Path

from ..api import anthropic_messages, as_streams
from ..auth.helpers import env_api_key_auth, lazy_o_auth
from ..auth.oauth.load import load_kimi_coding_o_auth
from ..auth.types import ProviderAuth
from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)
from ..model.models import CreateProviderOptions, Provider, create_provider

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "kimi-coding.json").read_text(encoding="utf-8")
)

KIMI_CODING_MODELS = flatten_chat_model_catalog("kimi-coding", _values)
KIMI_CODING_IMAGE_MODELS = flatten_image_model_catalog("kimi-coding", _values)
KIMI_CODING_CLASSIFIER_MODELS = flatten_classifier_model_catalog("kimi-coding", _values)


def kimi_coding_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="kimi-coding",
            name="Kimi For Coding",
            base_url="https://api.kimi.com/coding",
            auth=ProviderAuth(
                api_key=env_api_key_auth("Kimi API key", ["KIMI_API_KEY"]),
                oauth=lazy_o_auth(
                    {
                        "name": "Kimi Code (subscription)",
                        "isSubscription": True,
                        "loginLabel": "Sign in with Kimi Code",
                        "load": load_kimi_coding_o_auth,
                    }
                ),
            ),
            models=list(KIMI_CODING_MODELS.values()),
            api=as_streams(anthropic_messages),
        )
    )

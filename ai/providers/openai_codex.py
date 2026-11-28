"""OpenAI Codex provider 定义。"""

import json
from pathlib import Path

from ..api import as_streams, openai_codex_responses
from ..auth.helpers import lazy_o_auth
from ..auth.oauth.load import load_open_ai_codex_o_auth
from ..auth.types import ProviderAuth
from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)
from ..model.models import CreateProviderOptions, Provider, create_provider

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "openai-codex.json").read_text(encoding="utf-8")
)

OPENAI_CODEX_MODELS = flatten_chat_model_catalog("openai-codex", _values)
OPENAI_CODEX_IMAGE_MODELS = flatten_image_model_catalog("openai-codex", _values)
OPENAI_CODEX_CLASSIFIER_MODELS = flatten_classifier_model_catalog(
    "openai-codex", _values
)


def openai_codex_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="openai-codex",
            name="OpenAI Codex (legacy)",
            base_url="https://chatgpt.com/backend-api",
            auth=ProviderAuth(
                oauth=lazy_o_auth(
                    {
                        "name": "OpenAI (ChatGPT Plus/Pro)",
                        "isSubscription": True,
                        "load": load_open_ai_codex_o_auth,
                    }
                )
            ),
            models=list(OPENAI_CODEX_MODELS.values()),
            api=as_streams(openai_codex_responses),
        )
    )

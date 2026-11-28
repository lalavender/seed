"""xAI provider 定义。"""

import json
from pathlib import Path

from ..api import as_streams, openai_responses
from ..auth.helpers import env_api_key_auth, lazy_o_auth
from ..auth.oauth.load import load_xai_o_auth
from ..auth.types import ProviderAuth
from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)
from ..model.models import CreateProviderOptions, Provider, create_provider

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "xai.json").read_text(encoding="utf-8")
)

XAI_MODELS = flatten_chat_model_catalog("xai", _values)
XAI_IMAGE_MODELS = flatten_image_model_catalog("xai", _values)
XAI_CLASSIFIER_MODELS = flatten_classifier_model_catalog("xai", _values)


def xai_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="xai",
            name="xAI",
            base_url="https://api.x.ai/v1",
            auth=ProviderAuth(
                api_key=env_api_key_auth("xAI API key", ["XAI_API_KEY"]),
                oauth=lazy_o_auth(
                    {
                        "name": "xAI (Grok/X subscription)",
                        "isSubscription": True,
                        "loginLabel": "Sign in with SuperGrok or X Premium",
                        "load": load_xai_o_auth,
                    }
                ),
            ),
            models=list(XAI_MODELS.values()),
            api=as_streams(openai_responses),
        )
    )

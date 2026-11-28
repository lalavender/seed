"""Meta provider 定义。"""

import json
from pathlib import Path

from ..api import as_streams, openai_responses
from ..auth.helpers import env_api_key_auth, lazy_o_auth
from ..auth.oauth.load import load_meta_o_auth
from ..auth.types import ProviderAuth
from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)
from ..model.models import CreateProviderOptions, Provider, create_provider

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "meta.json").read_text(encoding="utf-8")
)

META_MODELS = flatten_chat_model_catalog("meta", _values)
META_IMAGE_MODELS = flatten_image_model_catalog("meta", _values)
META_CLASSIFIER_MODELS = flatten_classifier_model_catalog("meta", _values)


def meta_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="meta",
            name="Meta",
            base_url="https://api.meta.ai/v1",
            auth=ProviderAuth(
                api_key=env_api_key_auth("Meta Model API key", ["META_API_KEY"]),
                oauth=lazy_o_auth(
                    {
                        "name": "Meta (Muse subscription)",
                        "isSubscription": True,
                        "loginLabel": "Sign in with Meta",
                        "load": load_meta_o_auth,
                    }
                ),
            ),
            models=list(META_MODELS.values()),
            api=as_streams(openai_responses),
        )
    )


__all__ = ["meta_provider"]

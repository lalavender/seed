"""OpenRouter provider 定义。"""

import json
from pathlib import Path

from ..api import (
    anthropic_messages,
    as_streams,
    openai_completions,
    openrouter_images,
    typesafe_system_one,
)
from ..auth.helpers import env_api_key_auth, lazy_o_auth
from ..auth.oauth.load import load_open_router_o_auth
from ..auth.types import ProviderAuth
from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)
from ..model.models import CreateProviderOptions, Provider, create_provider

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "openrouter.json").read_text(encoding="utf-8")
)

OPENROUTER_MODELS = flatten_chat_model_catalog("openrouter", _values)
OPENROUTER_IMAGE_MODELS = flatten_image_model_catalog("openrouter", _values)
OPENROUTER_CLASSIFIER_MODELS = flatten_classifier_model_catalog("openrouter", _values)


def openrouter_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="openrouter",
            name="OpenRouter",
            base_url="https://openrouter.ai/api/v1",
            auth=ProviderAuth(
                api_key=env_api_key_auth("OpenRouter API key", ["OPENROUTER_API_KEY"]),
                oauth=lazy_o_auth(
                    {
                        "name": "OpenRouter OAuth",
                        "loginLabel": "Sign in with OpenRouter",
                        "load": load_open_router_o_auth,
                    }
                ),
            ),
            models=[
                *OPENROUTER_MODELS.values(),
                *OPENROUTER_IMAGE_MODELS.values(),
                *OPENROUTER_CLASSIFIER_MODELS.values(),
            ],
            api={
                "anthropic-messages": as_streams(anthropic_messages),
                "openai-completions": as_streams(openai_completions),
            },
            images={"openrouter-images": openrouter_images},
            # OpenRouter serves TypeSafe's System One protocol at /api/v1/systemone.
            classifiers={"typesafe-system-one": typesafe_system_one},
        )
    )

"""OpenCode provider 定义。"""

import json
from pathlib import Path

from ..api import (
    anthropic_messages,
    as_streams,
    google_generative_ai,
    openai_completions,
    openai_responses,
    typesafe_system_one,
)
from ..auth.helpers import env_api_key_auth
from ..auth.types import ProviderAuth
from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)
from ..model.models import CreateProviderOptions, Provider, create_provider
from .opencode_headers import with_open_code_session_header

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "opencode.json").read_text(encoding="utf-8")
)

OPENCODE_MODELS = flatten_chat_model_catalog("opencode", _values)
OPENCODE_IMAGE_MODELS = flatten_image_model_catalog("opencode", _values)
OPENCODE_CLASSIFIER_MODELS = flatten_classifier_model_catalog("opencode", _values)


def opencode_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="opencode",
            name="OpenCode Zen",
            auth=ProviderAuth(
                api_key=env_api_key_auth("OpenCode API key", ["OPENCODE_API_KEY"])
            ),
            models=[
                *OPENCODE_MODELS.values(),
                *OPENCODE_CLASSIFIER_MODELS.values(),
            ],
            api={
                "anthropic-messages": with_open_code_session_header(
                    as_streams(anthropic_messages)
                ),
                "google-generative-ai": with_open_code_session_header(
                    as_streams(google_generative_ai)
                ),
                "openai-completions": with_open_code_session_header(
                    as_streams(openai_completions)
                ),
                "openai-responses": with_open_code_session_header(
                    as_streams(openai_responses)
                ),
            },
            # OpenCode Zen serves TypeSafe's System One protocol at /zen/v1/systemone.
            classifiers={"typesafe-system-one": typesafe_system_one},
        )
    )

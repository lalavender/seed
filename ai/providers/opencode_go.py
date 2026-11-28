"""OpenCode Go provider 定义。"""

import json
from pathlib import Path

from ..api import anthropic_messages, as_streams, openai_completions, openai_responses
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
    (Path(__file__).parent / "data" / "opencode-go.json").read_text(encoding="utf-8")
)

OPENCODE_GO_MODELS = flatten_chat_model_catalog("opencode-go", _values)
OPENCODE_GO_IMAGE_MODELS = flatten_image_model_catalog("opencode-go", _values)
OPENCODE_GO_CLASSIFIER_MODELS = flatten_classifier_model_catalog("opencode-go", _values)


def opencode_go_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="opencode-go",
            name="OpenCode Go",
            auth=ProviderAuth(
                api_key=env_api_key_auth("OpenCode API key", ["OPENCODE_API_KEY"])
            ),
            models=list(OPENCODE_GO_MODELS.values()),
            api={
                "anthropic-messages": with_open_code_session_header(
                    as_streams(anthropic_messages)
                ),
                "openai-completions": with_open_code_session_header(
                    as_streams(openai_completions)
                ),
                "openai-responses": with_open_code_session_header(
                    as_streams(openai_responses)
                ),
            },
        )
    )

"""GitHub Copilot provider 定义。"""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from ..api import anthropic_messages, as_streams, openai_completions, openai_responses
from ..auth.helpers import env_api_key_auth, lazy_o_auth
from ..auth.oauth.load import load_git_hub_copilot_o_auth
from ..auth.types import Credential, ProviderAuth
from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)
from ..model.models import CreateProviderOptions, Provider, create_provider
from ..types import Api, Model

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "github-copilot.json").read_text(encoding="utf-8")
)

GITHUB_COPILOT_MODELS = flatten_chat_model_catalog("github-copilot", _values)
GITHUB_COPILOT_IMAGE_MODELS = flatten_image_model_catalog("github-copilot", _values)
GITHUB_COPILOT_CLASSIFIER_MODELS = flatten_classifier_model_catalog(
    "github-copilot", _values
)


def filter_copilot_models(
    models: Sequence[Model[Api]], credential: Credential | None
) -> Sequence[Model[Api]]:
    """OAuth tokens list the models the subscription may use."""
    if credential is None or credential.get("type") != "oauth":
        return models
    available_model_ids = cast("Any", credential).get("availableModelIds")
    if not isinstance(available_model_ids, list) or not all(
        isinstance(id, str) for id in available_model_ids
    ):
        return models
    available = set(available_model_ids)
    return [model for model in models if model["id"] in available]


def github_copilot_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="github-copilot",
            name="GitHub Copilot",
            base_url="https://api.individual.githubcopilot.com",
            auth=ProviderAuth(
                api_key=env_api_key_auth(
                    "GitHub Copilot token", ["COPILOT_GITHUB_TOKEN"]
                ),
                oauth=lazy_o_auth(
                    {
                        "name": "GitHub Copilot",
                        "isSubscription": True,
                        "load": load_git_hub_copilot_o_auth,
                    }
                ),
            ),
            models=list(GITHUB_COPILOT_MODELS.values()),
            filter_models=filter_copilot_models,
            api={
                "anthropic-messages": as_streams(anthropic_messages),
                "openai-completions": as_streams(openai_completions),
                "openai-responses": as_streams(openai_responses),
            },
        )
    )

"""Cloudflare AI Gateway provider 定义。"""

import json
from pathlib import Path

from ..api import anthropic_messages, as_streams, openai_completions, openai_responses
from ..auth.types import ProviderAuth
from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)
from ..model.models import CreateProviderOptions, Provider, create_provider
from .cloudflare_auth import cloudflare_ai_gateway_auth
from .cloudflare_stream import cloudflare_streams

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "cloudflare-ai-gateway.json").read_text(
        encoding="utf-8"
    )
)

CLOUDFLARE_AI_GATEWAY_MODELS = flatten_chat_model_catalog(
    "cloudflare-ai-gateway", _values
)
CLOUDFLARE_AI_GATEWAY_IMAGE_MODELS = flatten_image_model_catalog(
    "cloudflare-ai-gateway", _values
)
CLOUDFLARE_AI_GATEWAY_CLASSIFIER_MODELS = flatten_classifier_model_catalog(
    "cloudflare-ai-gateway", _values
)


def cloudflare_ai_gateway_provider() -> Provider:
    """The api map is pinned to all three APIs: the gateway catalog drops and
    restores ``workers-ai/*`` (openai-completions) entries over time."""
    return create_provider(
        CreateProviderOptions(
            id="cloudflare-ai-gateway",
            name="Cloudflare AI Gateway",
            auth=ProviderAuth(api_key=cloudflare_ai_gateway_auth()),
            models=list(CLOUDFLARE_AI_GATEWAY_MODELS.values()),
            api={
                "anthropic-messages": cloudflare_streams(
                    as_streams(anthropic_messages)
                ),
                "openai-completions": cloudflare_streams(
                    as_streams(openai_completions)
                ),
                "openai-responses": cloudflare_streams(as_streams(openai_responses)),
            },
        )
    )

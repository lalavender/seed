"""Cloudflare Workers AI provider 定义。"""

import json
from pathlib import Path

from ..api import as_streams, cloudflare_workers_ai_system_one, openai_completions
from ..auth.types import ProviderAuth
from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)
from ..model.models import CreateProviderOptions, Provider, create_provider
from .cloudflare_auth import cloudflare_workers_ai_auth
from .cloudflare_stream import cloudflare_classifier, cloudflare_streams

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "cloudflare-workers-ai.json").read_text(
        encoding="utf-8"
    )
)

CLOUDFLARE_WORKERS_AI_MODELS = flatten_chat_model_catalog(
    "cloudflare-workers-ai", _values
)
CLOUDFLARE_WORKERS_AI_IMAGE_MODELS = flatten_image_model_catalog(
    "cloudflare-workers-ai", _values
)
CLOUDFLARE_WORKERS_AI_CLASSIFIER_MODELS = flatten_classifier_model_catalog(
    "cloudflare-workers-ai", _values
)


def cloudflare_workers_ai_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="cloudflare-workers-ai",
            name="Cloudflare Workers AI",
            auth=ProviderAuth(api_key=cloudflare_workers_ai_auth()),
            models=[
                *CLOUDFLARE_WORKERS_AI_MODELS.values(),
                *CLOUDFLARE_WORKERS_AI_CLASSIFIER_MODELS.values(),
            ],
            api=cloudflare_streams(as_streams(openai_completions)),
            classifiers={
                "cloudflare-workers-ai-system-one": cloudflare_classifier(
                    cloudflare_workers_ai_system_one
                )
            },
        )
    )

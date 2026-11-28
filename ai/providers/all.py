"""内置 provider 注册表。"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from ..api import (
    anthropic_messages,
    as_streams,
    azure_openai_responses,
    bedrock_converse_stream,
    google_generative_ai,
    google_vertex,
    mistral_conversations,
    openai_codex_responses,
    openai_completions,
    openai_responses,
    pi_messages,
)
from ..model.models import CreateModelsOptions, Models, Provider, create_models
from ..model.models_generated import CLASSIFIER_MODELS, IMAGE_MODELS, MODELS
from ..types import (
    AnyModel,
    Api,
    ClassifierModel,
    ImageModel,
    Model,
    ProviderStreams,
)
from .amazon_bedrock import amazon_bedrock_provider
from .ant_ling import ant_ling_provider
from .anthropic import anthropic_provider
from .azure import azure_open_ai_responses_provider
from .baseten import baseten_provider
from .cerebras import cerebras_provider
from .cloudflare_ai_gateway import cloudflare_ai_gateway_provider
from .cloudflare_workers_ai import cloudflare_workers_ai_provider
from .deepseek import deepseek_provider
from .fireworks import fireworks_provider
from .github_copilot import github_copilot_provider
from .google import google_provider
from .google_vertex import google_vertex_provider
from .groq import groq_provider
from .huggingface import huggingface_provider
from .kimi_coding import kimi_coding_provider
from .meta import meta_provider
from .minimax import minimax_provider
from .minimax_cn import minimax_cn_provider
from .mistral import mistral_provider
from .moonshotai import moonshotai_provider
from .moonshotai_cn import moonshotai_cn_provider
from .nvidia import nvidia_provider
from .openai import openai_provider
from .openai_codex import openai_codex_provider
from .opencode import opencode_provider
from .opencode_go import opencode_go_provider
from .openrouter import openrouter_provider
from .qwen_token_plan import qwen_token_plan_provider
from .qwen_token_plan_cn import qwen_token_plan_cn_provider
from .qwen_token_plan_individual import qwen_token_plan_individual_provider
from .radius import radius_provider
from .together import together_provider
from .typesafe import typesafe_provider
from .vercel_ai_gateway import vercel_ai_gateway_provider
from .xai import xai_provider
from .xiaomi import xiaomi_provider
from .xiaomi_token_plan_ams import xiaomi_token_plan_ams_provider
from .xiaomi_token_plan_cn import xiaomi_token_plan_cn_provider
from .xiaomi_token_plan_sgp import xiaomi_token_plan_sgp_provider
from .zai import zai_provider
from .zai_coding_cn import zai_coding_cn_provider

#: 内置协议实现：自定义 provider 复用内置 api 名（如 ``openai-completions``）时的实现来源。
_BUILTIN_API_IMPLEMENTATIONS: dict[Api, ProviderStreams] = {
    "anthropic-messages": as_streams(anthropic_messages),
    "openai-completions": as_streams(openai_completions),
    "openai-responses": as_streams(openai_responses),
    "openai-codex-responses": as_streams(openai_codex_responses),
    "azure-openai-responses": as_streams(azure_openai_responses),
    "google-generative-ai": as_streams(google_generative_ai),
    "google-vertex": as_streams(google_vertex),
    "mistral-conversations": as_streams(mistral_conversations),
    "bedrock-converse-stream": as_streams(bedrock_converse_stream),
    "pi-messages": as_streams(pi_messages),
}


def get_builtin_api_implementation(api: Api) -> ProviderStreams | None:
    """按 api id 取内置协议实现；未知 api 返回 ``None``。"""
    return _BUILTIN_API_IMPLEMENTATIONS.get(api)


_model_data_manifest: dict[str, Any] = json.loads(
    (Path(__file__).parent / "data" / ".manifest.json").read_text(encoding="utf-8")
)


def _provider_catalog(
    catalog: dict[str, dict[str, Any]], provider: str
) -> dict[str, Any]:
    return catalog.get(provider) or {}


def get_builtin_model(provider: str, model_id: str) -> Model[Any] | None:
    """Typed read of one generated built-in chat model."""
    return cast("Model[Any]", _provider_catalog(MODELS, provider).get(model_id))


def get_builtin_image_model(provider: str, model_id: str) -> ImageModel[Any] | None:
    """Typed read of one generated built-in image model."""
    return cast(
        "ImageModel[Any]", _provider_catalog(IMAGE_MODELS, provider).get(model_id)
    )


def get_builtin_classifier_model(
    provider: str, model_id: str
) -> ClassifierModel[Any] | None:
    """Typed read of one generated built-in classifier model."""
    return cast(
        "ClassifierModel[Any]",
        _provider_catalog(CLASSIFIER_MODELS, provider).get(model_id),
    )


def get_builtin_providers() -> list[str]:
    return list(MODELS.keys())


def get_builtin_model_data_generated_at() -> int | None:
    """Generation timestamp shared by all built-in provider catalogs."""
    generated_at = _model_data_manifest.get("generatedAt")
    if not isinstance(generated_at, str):
        return None
    try:
        parsed = datetime.fromisoformat(generated_at)
    except ValueError:
        return None
    return int(parsed.timestamp() * 1000)


def get_builtin_models(provider: str) -> list[Model[Any]]:
    return [
        cast("Model[Any]", model)
        for model in _provider_catalog(MODELS, provider).values()
    ]


def get_builtin_image_models(provider: str) -> list[ImageModel[Any]]:
    return [
        cast("ImageModel[Any]", model)
        for model in _provider_catalog(IMAGE_MODELS, provider).values()
    ]


def get_builtin_classifier_models(provider: str) -> list[ClassifierModel[Any]]:
    return [
        cast("ClassifierModel[Any]", model)
        for model in _provider_catalog(CLASSIFIER_MODELS, provider).values()
    ]


def get_all_builtin_models(provider: str) -> list[AnyModel]:
    models: list[AnyModel] = []
    models.extend(cast("Any", get_builtin_models(provider)))
    models.extend(cast("Any", get_builtin_image_models(provider)))
    models.extend(cast("Any", get_builtin_classifier_models(provider)))
    return models


def builtin_providers() -> list[Provider]:
    """All built-in providers, freshly constructed."""
    return [
        amazon_bedrock_provider(),
        ant_ling_provider(),
        anthropic_provider(),
        azure_open_ai_responses_provider(),
        baseten_provider(),
        cerebras_provider(),
        cloudflare_ai_gateway_provider(),
        cloudflare_workers_ai_provider(),
        deepseek_provider(),
        fireworks_provider(),
        github_copilot_provider(),
        google_provider(),
        google_vertex_provider(),
        groq_provider(),
        huggingface_provider(),
        kimi_coding_provider(),
        meta_provider(),
        minimax_provider(),
        minimax_cn_provider(),
        mistral_provider(),
        moonshotai_provider(),
        moonshotai_cn_provider(),
        nvidia_provider(),
        openai_provider(),
        openai_codex_provider(),
        opencode_provider(),
        opencode_go_provider(),
        openrouter_provider(),
        qwen_token_plan_provider(),
        qwen_token_plan_cn_provider(),
        qwen_token_plan_individual_provider(),
        radius_provider(),
        together_provider(),
        typesafe_provider(),
        vercel_ai_gateway_provider(),
        xai_provider(),
        xiaomi_provider(),
        xiaomi_token_plan_ams_provider(),
        xiaomi_token_plan_cn_provider(),
        xiaomi_token_plan_sgp_provider(),
        zai_provider(),
        zai_coding_cn_provider(),
    ]


def builtin_models(options: CreateModelsOptions | None = None) -> Models:
    """A ``Models`` collection with every built-in provider registered."""
    models = create_models(options)
    for provider in builtin_providers():
        models.set_provider(provider)
    return models

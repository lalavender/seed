"""Generated static model catalogs.

Data lives in ``providers/data/<provider>.json`` and is keyed by API and
``type:id``; the provider modules flatten it by model type.
"""

from typing import Any

from ..providers.amazon_bedrock import (
    AMAZON_BEDROCK_CLASSIFIER_MODELS,
    AMAZON_BEDROCK_IMAGE_MODELS,
    AMAZON_BEDROCK_MODELS,
)
from ..providers.ant_ling import (
    ANT_LING_CLASSIFIER_MODELS,
    ANT_LING_IMAGE_MODELS,
    ANT_LING_MODELS,
)
from ..providers.anthropic import (
    ANTHROPIC_CLASSIFIER_MODELS,
    ANTHROPIC_IMAGE_MODELS,
    ANTHROPIC_MODELS,
)
from ..providers.azure import (
    AZURE_CLASSIFIER_MODELS,
    AZURE_IMAGE_MODELS,
    AZURE_MODELS,
)
from ..providers.baseten import (
    BASETEN_CLASSIFIER_MODELS,
    BASETEN_IMAGE_MODELS,
    BASETEN_MODELS,
)
from ..providers.cerebras import (
    CEREBRAS_CLASSIFIER_MODELS,
    CEREBRAS_IMAGE_MODELS,
    CEREBRAS_MODELS,
)
from ..providers.cloudflare_ai_gateway import (
    CLOUDFLARE_AI_GATEWAY_CLASSIFIER_MODELS,
    CLOUDFLARE_AI_GATEWAY_IMAGE_MODELS,
    CLOUDFLARE_AI_GATEWAY_MODELS,
)
from ..providers.cloudflare_workers_ai import (
    CLOUDFLARE_WORKERS_AI_CLASSIFIER_MODELS,
    CLOUDFLARE_WORKERS_AI_IMAGE_MODELS,
    CLOUDFLARE_WORKERS_AI_MODELS,
)
from ..providers.deepseek import (
    DEEPSEEK_CLASSIFIER_MODELS,
    DEEPSEEK_IMAGE_MODELS,
    DEEPSEEK_MODELS,
)
from ..providers.fireworks import (
    FIREWORKS_CLASSIFIER_MODELS,
    FIREWORKS_IMAGE_MODELS,
    FIREWORKS_MODELS,
)
from ..providers.github_copilot import (
    GITHUB_COPILOT_CLASSIFIER_MODELS,
    GITHUB_COPILOT_IMAGE_MODELS,
    GITHUB_COPILOT_MODELS,
)
from ..providers.google import (
    GOOGLE_CLASSIFIER_MODELS,
    GOOGLE_IMAGE_MODELS,
    GOOGLE_MODELS,
)
from ..providers.google_vertex import (
    GOOGLE_VERTEX_CLASSIFIER_MODELS,
    GOOGLE_VERTEX_IMAGE_MODELS,
    GOOGLE_VERTEX_MODELS,
)
from ..providers.groq import (
    GROQ_CLASSIFIER_MODELS,
    GROQ_IMAGE_MODELS,
    GROQ_MODELS,
)
from ..providers.huggingface import (
    HUGGINGFACE_CLASSIFIER_MODELS,
    HUGGINGFACE_IMAGE_MODELS,
    HUGGINGFACE_MODELS,
)
from ..providers.kimi_coding import (
    KIMI_CODING_CLASSIFIER_MODELS,
    KIMI_CODING_IMAGE_MODELS,
    KIMI_CODING_MODELS,
)
from ..providers.meta import (
    META_CLASSIFIER_MODELS,
    META_IMAGE_MODELS,
    META_MODELS,
)
from ..providers.minimax import (
    MINIMAX_CLASSIFIER_MODELS,
    MINIMAX_IMAGE_MODELS,
    MINIMAX_MODELS,
)
from ..providers.minimax_cn import (
    MINIMAX_CN_CLASSIFIER_MODELS,
    MINIMAX_CN_IMAGE_MODELS,
    MINIMAX_CN_MODELS,
)
from ..providers.mistral import (
    MISTRAL_CLASSIFIER_MODELS,
    MISTRAL_IMAGE_MODELS,
    MISTRAL_MODELS,
)
from ..providers.moonshotai import (
    MOONSHOTAI_CLASSIFIER_MODELS,
    MOONSHOTAI_IMAGE_MODELS,
    MOONSHOTAI_MODELS,
)
from ..providers.moonshotai_cn import (
    MOONSHOTAI_CN_CLASSIFIER_MODELS,
    MOONSHOTAI_CN_IMAGE_MODELS,
    MOONSHOTAI_CN_MODELS,
)
from ..providers.nvidia import (
    NVIDIA_CLASSIFIER_MODELS,
    NVIDIA_IMAGE_MODELS,
    NVIDIA_MODELS,
)
from ..providers.openai import (
    OPENAI_CLASSIFIER_MODELS,
    OPENAI_IMAGE_MODELS,
    OPENAI_MODELS,
)
from ..providers.openai_codex import (
    OPENAI_CODEX_CLASSIFIER_MODELS,
    OPENAI_CODEX_IMAGE_MODELS,
    OPENAI_CODEX_MODELS,
)
from ..providers.opencode import (
    OPENCODE_CLASSIFIER_MODELS,
    OPENCODE_IMAGE_MODELS,
    OPENCODE_MODELS,
)
from ..providers.opencode_go import (
    OPENCODE_GO_CLASSIFIER_MODELS,
    OPENCODE_GO_IMAGE_MODELS,
    OPENCODE_GO_MODELS,
)
from ..providers.openrouter import (
    OPENROUTER_CLASSIFIER_MODELS,
    OPENROUTER_IMAGE_MODELS,
    OPENROUTER_MODELS,
)
from ..providers.qwen_token_plan import (
    QWEN_TOKEN_PLAN_CLASSIFIER_MODELS,
    QWEN_TOKEN_PLAN_IMAGE_MODELS,
    QWEN_TOKEN_PLAN_MODELS,
)
from ..providers.qwen_token_plan_cn import (
    QWEN_TOKEN_PLAN_CN_CLASSIFIER_MODELS,
    QWEN_TOKEN_PLAN_CN_IMAGE_MODELS,
    QWEN_TOKEN_PLAN_CN_MODELS,
)
from ..providers.qwen_token_plan_individual import (
    QWEN_TOKEN_PLAN_INDIVIDUAL_CLASSIFIER_MODELS,
    QWEN_TOKEN_PLAN_INDIVIDUAL_IMAGE_MODELS,
    QWEN_TOKEN_PLAN_INDIVIDUAL_MODELS,
)
from ..providers.qwen_token_plan_individual_cn_models import (
    QWEN_TOKEN_PLAN_INDIVIDUAL_CN_CLASSIFIER_MODELS,
    QWEN_TOKEN_PLAN_INDIVIDUAL_CN_IMAGE_MODELS,
    QWEN_TOKEN_PLAN_INDIVIDUAL_CN_MODELS,
)
from ..providers.radius import (
    RADIUS_CLASSIFIER_MODELS,
    RADIUS_IMAGE_MODELS,
    RADIUS_MODELS,
)
from ..providers.together import (
    TOGETHER_CLASSIFIER_MODELS,
    TOGETHER_IMAGE_MODELS,
    TOGETHER_MODELS,
)
from ..providers.typesafe import (
    TYPESAFE_CLASSIFIER_MODELS,
    TYPESAFE_IMAGE_MODELS,
    TYPESAFE_MODELS,
)
from ..providers.vercel_ai_gateway import (
    VERCEL_AI_GATEWAY_CLASSIFIER_MODELS,
    VERCEL_AI_GATEWAY_IMAGE_MODELS,
    VERCEL_AI_GATEWAY_MODELS,
)
from ..providers.xai import (
    XAI_CLASSIFIER_MODELS,
    XAI_IMAGE_MODELS,
    XAI_MODELS,
)
from ..providers.xiaomi import (
    XIAOMI_CLASSIFIER_MODELS,
    XIAOMI_IMAGE_MODELS,
    XIAOMI_MODELS,
)
from ..providers.xiaomi_token_plan_ams import (
    XIAOMI_TOKEN_PLAN_AMS_CLASSIFIER_MODELS,
    XIAOMI_TOKEN_PLAN_AMS_IMAGE_MODELS,
    XIAOMI_TOKEN_PLAN_AMS_MODELS,
)
from ..providers.xiaomi_token_plan_cn import (
    XIAOMI_TOKEN_PLAN_CN_CLASSIFIER_MODELS,
    XIAOMI_TOKEN_PLAN_CN_IMAGE_MODELS,
    XIAOMI_TOKEN_PLAN_CN_MODELS,
)
from ..providers.xiaomi_token_plan_sgp import (
    XIAOMI_TOKEN_PLAN_SGP_CLASSIFIER_MODELS,
    XIAOMI_TOKEN_PLAN_SGP_IMAGE_MODELS,
    XIAOMI_TOKEN_PLAN_SGP_MODELS,
)
from ..providers.zai import (
    ZAI_CLASSIFIER_MODELS,
    ZAI_IMAGE_MODELS,
    ZAI_MODELS,
)
from ..providers.zai_coding_cn import (
    ZAI_CODING_CN_CLASSIFIER_MODELS,
    ZAI_CODING_CN_IMAGE_MODELS,
    ZAI_CODING_CN_MODELS,
)
from ..types import ClassifierModel, ImageModel, Model

MODELS: dict[str, dict[str, Model[Any]]] = {
    "amazon-bedrock": AMAZON_BEDROCK_MODELS,
    "ant-ling": ANT_LING_MODELS,
    "anthropic": ANTHROPIC_MODELS,
    "azure": AZURE_MODELS,
    "baseten": BASETEN_MODELS,
    "cerebras": CEREBRAS_MODELS,
    "cloudflare-ai-gateway": CLOUDFLARE_AI_GATEWAY_MODELS,
    "cloudflare-workers-ai": CLOUDFLARE_WORKERS_AI_MODELS,
    "deepseek": DEEPSEEK_MODELS,
    "fireworks": FIREWORKS_MODELS,
    "github-copilot": GITHUB_COPILOT_MODELS,
    "google-vertex": GOOGLE_VERTEX_MODELS,
    "google": GOOGLE_MODELS,
    "groq": GROQ_MODELS,
    "huggingface": HUGGINGFACE_MODELS,
    "kimi-coding": KIMI_CODING_MODELS,
    "meta": META_MODELS,
    "minimax-cn": MINIMAX_CN_MODELS,
    "minimax": MINIMAX_MODELS,
    "mistral": MISTRAL_MODELS,
    "moonshotai-cn": MOONSHOTAI_CN_MODELS,
    "moonshotai": MOONSHOTAI_MODELS,
    "nvidia": NVIDIA_MODELS,
    "openai-codex": OPENAI_CODEX_MODELS,
    "openai": OPENAI_MODELS,
    "opencode-go": OPENCODE_GO_MODELS,
    "opencode": OPENCODE_MODELS,
    "openrouter": OPENROUTER_MODELS,
    "qwen-token-plan-cn": QWEN_TOKEN_PLAN_CN_MODELS,
    "qwen-token-plan-individual-cn": QWEN_TOKEN_PLAN_INDIVIDUAL_CN_MODELS,
    "qwen-token-plan-individual": QWEN_TOKEN_PLAN_INDIVIDUAL_MODELS,
    "qwen-token-plan": QWEN_TOKEN_PLAN_MODELS,
    "radius": RADIUS_MODELS,
    "together": TOGETHER_MODELS,
    "typesafe": TYPESAFE_MODELS,
    "vercel-ai-gateway": VERCEL_AI_GATEWAY_MODELS,
    "xai": XAI_MODELS,
    "xiaomi-token-plan-ams": XIAOMI_TOKEN_PLAN_AMS_MODELS,
    "xiaomi-token-plan-cn": XIAOMI_TOKEN_PLAN_CN_MODELS,
    "xiaomi-token-plan-sgp": XIAOMI_TOKEN_PLAN_SGP_MODELS,
    "xiaomi": XIAOMI_MODELS,
    "zai-coding-cn": ZAI_CODING_CN_MODELS,
    "zai": ZAI_MODELS,
}

IMAGE_MODELS: dict[str, dict[str, ImageModel[Any]]] = {
    "amazon-bedrock": AMAZON_BEDROCK_IMAGE_MODELS,
    "ant-ling": ANT_LING_IMAGE_MODELS,
    "anthropic": ANTHROPIC_IMAGE_MODELS,
    "azure": AZURE_IMAGE_MODELS,
    "baseten": BASETEN_IMAGE_MODELS,
    "cerebras": CEREBRAS_IMAGE_MODELS,
    "cloudflare-ai-gateway": CLOUDFLARE_AI_GATEWAY_IMAGE_MODELS,
    "cloudflare-workers-ai": CLOUDFLARE_WORKERS_AI_IMAGE_MODELS,
    "deepseek": DEEPSEEK_IMAGE_MODELS,
    "fireworks": FIREWORKS_IMAGE_MODELS,
    "github-copilot": GITHUB_COPILOT_IMAGE_MODELS,
    "google-vertex": GOOGLE_VERTEX_IMAGE_MODELS,
    "google": GOOGLE_IMAGE_MODELS,
    "groq": GROQ_IMAGE_MODELS,
    "huggingface": HUGGINGFACE_IMAGE_MODELS,
    "kimi-coding": KIMI_CODING_IMAGE_MODELS,
    "meta": META_IMAGE_MODELS,
    "minimax-cn": MINIMAX_CN_IMAGE_MODELS,
    "minimax": MINIMAX_IMAGE_MODELS,
    "mistral": MISTRAL_IMAGE_MODELS,
    "moonshotai-cn": MOONSHOTAI_CN_IMAGE_MODELS,
    "moonshotai": MOONSHOTAI_IMAGE_MODELS,
    "nvidia": NVIDIA_IMAGE_MODELS,
    "openai-codex": OPENAI_CODEX_IMAGE_MODELS,
    "openai": OPENAI_IMAGE_MODELS,
    "opencode-go": OPENCODE_GO_IMAGE_MODELS,
    "opencode": OPENCODE_IMAGE_MODELS,
    "openrouter": OPENROUTER_IMAGE_MODELS,
    "qwen-token-plan-cn": QWEN_TOKEN_PLAN_CN_IMAGE_MODELS,
    "qwen-token-plan-individual-cn": QWEN_TOKEN_PLAN_INDIVIDUAL_CN_IMAGE_MODELS,
    "qwen-token-plan-individual": QWEN_TOKEN_PLAN_INDIVIDUAL_IMAGE_MODELS,
    "qwen-token-plan": QWEN_TOKEN_PLAN_IMAGE_MODELS,
    "radius": RADIUS_IMAGE_MODELS,
    "together": TOGETHER_IMAGE_MODELS,
    "typesafe": TYPESAFE_IMAGE_MODELS,
    "vercel-ai-gateway": VERCEL_AI_GATEWAY_IMAGE_MODELS,
    "xai": XAI_IMAGE_MODELS,
    "xiaomi-token-plan-ams": XIAOMI_TOKEN_PLAN_AMS_IMAGE_MODELS,
    "xiaomi-token-plan-cn": XIAOMI_TOKEN_PLAN_CN_IMAGE_MODELS,
    "xiaomi-token-plan-sgp": XIAOMI_TOKEN_PLAN_SGP_IMAGE_MODELS,
    "xiaomi": XIAOMI_IMAGE_MODELS,
    "zai-coding-cn": ZAI_CODING_CN_IMAGE_MODELS,
    "zai": ZAI_IMAGE_MODELS,
}

CLASSIFIER_MODELS: dict[str, dict[str, ClassifierModel[Any]]] = {
    "amazon-bedrock": AMAZON_BEDROCK_CLASSIFIER_MODELS,
    "ant-ling": ANT_LING_CLASSIFIER_MODELS,
    "anthropic": ANTHROPIC_CLASSIFIER_MODELS,
    "azure": AZURE_CLASSIFIER_MODELS,
    "baseten": BASETEN_CLASSIFIER_MODELS,
    "cerebras": CEREBRAS_CLASSIFIER_MODELS,
    "cloudflare-ai-gateway": CLOUDFLARE_AI_GATEWAY_CLASSIFIER_MODELS,
    "cloudflare-workers-ai": CLOUDFLARE_WORKERS_AI_CLASSIFIER_MODELS,
    "deepseek": DEEPSEEK_CLASSIFIER_MODELS,
    "fireworks": FIREWORKS_CLASSIFIER_MODELS,
    "github-copilot": GITHUB_COPILOT_CLASSIFIER_MODELS,
    "google-vertex": GOOGLE_VERTEX_CLASSIFIER_MODELS,
    "google": GOOGLE_CLASSIFIER_MODELS,
    "groq": GROQ_CLASSIFIER_MODELS,
    "huggingface": HUGGINGFACE_CLASSIFIER_MODELS,
    "kimi-coding": KIMI_CODING_CLASSIFIER_MODELS,
    "meta": META_CLASSIFIER_MODELS,
    "minimax-cn": MINIMAX_CN_CLASSIFIER_MODELS,
    "minimax": MINIMAX_CLASSIFIER_MODELS,
    "mistral": MISTRAL_CLASSIFIER_MODELS,
    "moonshotai-cn": MOONSHOTAI_CN_CLASSIFIER_MODELS,
    "moonshotai": MOONSHOTAI_CLASSIFIER_MODELS,
    "nvidia": NVIDIA_CLASSIFIER_MODELS,
    "openai-codex": OPENAI_CODEX_CLASSIFIER_MODELS,
    "openai": OPENAI_CLASSIFIER_MODELS,
    "opencode-go": OPENCODE_GO_CLASSIFIER_MODELS,
    "opencode": OPENCODE_CLASSIFIER_MODELS,
    "openrouter": OPENROUTER_CLASSIFIER_MODELS,
    "qwen-token-plan-cn": QWEN_TOKEN_PLAN_CN_CLASSIFIER_MODELS,
    "qwen-token-plan-individual-cn": QWEN_TOKEN_PLAN_INDIVIDUAL_CN_CLASSIFIER_MODELS,
    "qwen-token-plan-individual": QWEN_TOKEN_PLAN_INDIVIDUAL_CLASSIFIER_MODELS,
    "qwen-token-plan": QWEN_TOKEN_PLAN_CLASSIFIER_MODELS,
    "radius": RADIUS_CLASSIFIER_MODELS,
    "together": TOGETHER_CLASSIFIER_MODELS,
    "typesafe": TYPESAFE_CLASSIFIER_MODELS,
    "vercel-ai-gateway": VERCEL_AI_GATEWAY_CLASSIFIER_MODELS,
    "xai": XAI_CLASSIFIER_MODELS,
    "xiaomi-token-plan-ams": XIAOMI_TOKEN_PLAN_AMS_CLASSIFIER_MODELS,
    "xiaomi-token-plan-cn": XIAOMI_TOKEN_PLAN_CN_CLASSIFIER_MODELS,
    "xiaomi-token-plan-sgp": XIAOMI_TOKEN_PLAN_SGP_CLASSIFIER_MODELS,
    "xiaomi": XIAOMI_CLASSIFIER_MODELS,
    "zai-coding-cn": ZAI_CODING_CN_CLASSIFIER_MODELS,
    "zai": ZAI_CLASSIFIER_MODELS,
}

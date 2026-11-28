"""从环境变量解析 API key。"""

import os
from pathlib import Path

from .types import KnownProvider, ProviderEnv
from .utils.provider_env import get_provider_env_value

#: 环境已认证但无可用 key 时的哨兵值（如 AWS/Vertex 的默认凭据链）。
AMBIENT_AUTH_MARKER = "<authenticated>"

ANTHROPIC_AUTH_TOKEN_ENV = "ANTHROPIC_AUTH_TOKEN"
ANTHROPIC_OAUTH_TOKEN_ENV = "ANTHROPIC_OAUTH_TOKEN"
ANTHROPIC_API_KEY_ENV = "ANTHROPIC_API_KEY"
ANTHROPIC_FEDERATION_RULE_ID_ENV = "ANTHROPIC_FEDERATION_RULE_ID"
ANTHROPIC_ORGANIZATION_ID_ENV = "ANTHROPIC_ORGANIZATION_ID"
ANTHROPIC_SERVICE_ACCOUNT_ID_ENV = "ANTHROPIC_SERVICE_ACCOUNT_ID"
ANTHROPIC_IDENTITY_TOKEN_FILE_ENV = "ANTHROPIC_IDENTITY_TOKEN_FILE"
ANTHROPIC_WORKSPACE_ID_ENV = "ANTHROPIC_WORKSPACE_ID"

_cached_vertex_adc_credentials_exists: bool | None = None


def has_vertex_adc_credentials(env: ProviderEnv | None = None) -> bool:
    global _cached_vertex_adc_credentials_exists

    explicit_credentials_path = (env or {}).get("GOOGLE_APPLICATION_CREDENTIALS")
    if explicit_credentials_path:
        return os.path.exists(explicit_credentials_path)

    if _cached_vertex_adc_credentials_exists is None:
        # Check GOOGLE_APPLICATION_CREDENTIALS first (the standard way), then the
        # default ADC path written by `gcloud auth application-default login`.
        gac_path = get_provider_env_value("GOOGLE_APPLICATION_CREDENTIALS", env)
        if gac_path:
            _cached_vertex_adc_credentials_exists = os.path.exists(gac_path)
        else:
            default_path = (
                Path.home()
                / ".config"
                / "gcloud"
                / "application_default_credentials.json"
            )
            _cached_vertex_adc_credentials_exists = default_path.exists()
    return _cached_vertex_adc_credentials_exists


def get_api_key_env_vars(provider: str) -> list[str] | None:
    if provider == "github-copilot":
        return ["COPILOT_GITHUB_TOKEN"]

    # ANTHROPIC_AUTH_TOKEN participates in env discovery/status, but getEnvApiKey()
    # skips it because requests must pass it as `Authorization: Bearer`.
    if provider == "anthropic":
        return [
            ANTHROPIC_AUTH_TOKEN_ENV,
            ANTHROPIC_OAUTH_TOKEN_ENV,
            ANTHROPIC_API_KEY_ENV,
        ]

    env_map: dict[str, str | list[str]] = {
        "ant-ling": "ANT_LING_API_KEY",
        "qwen-token-plan": ["QWEN_TOKEN_PLAN_TEAM_API_KEY", "QWEN_TOKEN_PLAN_API_KEY"],
        "qwen-token-plan-cn": [
            "QWEN_TOKEN_PLAN_TEAM_CN_API_KEY",
            "QWEN_TOKEN_PLAN_CN_API_KEY",
        ],
        "qwen-token-plan-individual": [
            "QWEN_TOKEN_PLAN_INDIVIDUAL_API_KEY",
            "QWEN_TOKEN_PLAN_API_KEY",
        ],
        "qwen-token-plan-individual-cn": [
            "QWEN_TOKEN_PLAN_INDIVIDUAL_CN_API_KEY",
            "QWEN_TOKEN_PLAN_CN_API_KEY",
        ],
        "openai": "OPENAI_API_KEY",
        "azure": "AZURE_OPENAI_API_KEY",
        "nvidia": "NVIDIA_API_KEY",
        "deepseek": "DEEPSEEK_API_KEY",
        "google": "GEMINI_API_KEY",
        "google-vertex": "GOOGLE_CLOUD_API_KEY",
        "groq": "GROQ_API_KEY",
        "cerebras": "CEREBRAS_API_KEY",
        "xai": "XAI_API_KEY",
        "typesafe": "TYPESAFE_API_KEY",
        "radius": "RADIUS_API_KEY",
        "openrouter": "OPENROUTER_API_KEY",
        "vercel-ai-gateway": "AI_GATEWAY_API_KEY",
        "zai": "ZAI_API_KEY",
        "zai-coding-cn": "ZAI_CODING_CN_API_KEY",
        "mistral": "MISTRAL_API_KEY",
        "minimax": "MINIMAX_API_KEY",
        "minimax-cn": "MINIMAX_CN_API_KEY",
        "moonshotai": "MOONSHOT_API_KEY",
        "moonshotai-cn": "MOONSHOT_API_KEY",
        "huggingface": "HF_TOKEN",
        "fireworks": "FIREWORKS_API_KEY",
        "together": "TOGETHER_API_KEY",
        "baseten": "BASETEN_API_KEY",
        "opencode": "OPENCODE_API_KEY",
        "opencode-go": "OPENCODE_API_KEY",
        "kimi-coding": "KIMI_API_KEY",
        "meta": "META_API_KEY",
        "cloudflare-workers-ai": "CLOUDFLARE_API_KEY",
        "cloudflare-ai-gateway": "CLOUDFLARE_API_KEY",
        "xiaomi": "XIAOMI_API_KEY",
        "xiaomi-token-plan-cn": "XIAOMI_TOKEN_PLAN_CN_API_KEY",
        "xiaomi-token-plan-ams": "XIAOMI_TOKEN_PLAN_AMS_API_KEY",
        "xiaomi-token-plan-sgp": "XIAOMI_TOKEN_PLAN_SGP_API_KEY",
    }

    env_vars = env_map.get(provider)
    if env_vars is None:
        return None
    return [env_vars] if isinstance(env_vars, str) else env_vars


def find_env_keys(
    provider: KnownProvider | str, env: ProviderEnv | None = None
) -> list[str] | None:
    """Find configured environment variables that can provide an API key for a provider.

    Only actual API key variables are reported; ambient credential sources such as
    AWS profiles, AWS IAM credentials, and Google ADC are excluded.
    """
    env_vars = get_api_key_env_vars(provider)
    if not env_vars:
        return None
    found = [env_var for env_var in env_vars if get_provider_env_value(env_var, env)]
    return found or None


def get_env_api_key(
    provider: KnownProvider | str, env: ProviderEnv | None = None
) -> str | None:
    """API key for a provider from known environment variables, e.g. ``OPENAI_API_KEY``.

    Never returns OAuth tokens.
    """
    env_keys = find_env_keys(provider, env)
    api_key_env = None
    if env_keys:
        api_key_env = (
            next((key for key in env_keys if key != ANTHROPIC_AUTH_TOKEN_ENV), None)
            if provider == "anthropic"
            else env_keys[0]
        )
    if api_key_env:
        return get_provider_env_value(api_key_env, env)

    # Vertex AI supports either an explicit API key or Application Default
    # Credentials, configured via `gcloud auth application-default login`.
    if provider == "google-vertex":
        has_credentials = has_vertex_adc_credentials(env)
        has_project = bool(
            get_provider_env_value("GOOGLE_CLOUD_PROJECT", env)
            or get_provider_env_value("GCLOUD_PROJECT", env)
        )
        has_location = bool(get_provider_env_value("GOOGLE_CLOUD_LOCATION", env))
        if has_credentials and has_project and has_location:
            return AMBIENT_AUTH_MARKER

    if provider == "amazon-bedrock":  # noqa: SIM102 - keeps the listed credential sources together
        # 1. AWS_PROFILE - named profile from ~/.aws/credentials
        # 2. AWS_ACCESS_KEY_ID + AWS_SECRET_ACCESS_KEY - standard IAM keys
        # 3. AWS_BEARER_TOKEN_BEDROCK - Bedrock bearer token
        # 4. AWS_CONTAINER_CREDENTIALS_RELATIVE_URI - ECS task roles
        # 5. AWS_CONTAINER_CREDENTIALS_FULL_URI - ECS task roles (full URI)
        # 6. AWS_WEB_IDENTITY_TOKEN_FILE - IRSA (IAM Roles for Service Accounts)
        if (
            get_provider_env_value("AWS_PROFILE", env)
            or (
                get_provider_env_value("AWS_ACCESS_KEY_ID", env)
                and get_provider_env_value("AWS_SECRET_ACCESS_KEY", env)
            )
            or get_provider_env_value("AWS_BEARER_TOKEN_BEDROCK", env)
            or get_provider_env_value("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", env)
            or get_provider_env_value("AWS_CONTAINER_CREDENTIALS_FULL_URI", env)
            or get_provider_env_value("AWS_WEB_IDENTITY_TOKEN_FILE", env)
        ):
            return AMBIENT_AUTH_MARKER

    return None

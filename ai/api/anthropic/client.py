"""Anthropic 鉴权与客户端请求头."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from ...types import Model, ProviderEnv, ProviderHeaders
from ...utils.http import has_header
from ...utils.identity import ClientIdentity, get_identity_headers
from ...utils.model_support import get_provider_env_value
from .convert import get_anthropic_compat, is_o_auth_token
from .shared import claude_code_version

# ---------------------------------------------------------------------------
# 客户端与流式传输
# ---------------------------------------------------------------------------


def has_request_auth(api_key: str | None, headers: ProviderHeaders | None) -> bool:
    return (
        bool(api_key)
        or has_header(headers, "authorization")
        or has_header(headers, "x-api-key")
        or has_header(headers, "cf-aig-authorization")
    )


def assert_request_auth(
    provider: str, api_key: str | None, headers: ProviderHeaders | None
) -> None:
    if not has_request_auth(api_key, headers):
        raise RuntimeError(f"No API key for provider: {provider}")


def get_anthropic_federation(
    model: Model[Literal["anthropic-messages"]],
    api_key: str | None,
    headers: ProviderHeaders | None,
    env: ProviderEnv | None = None,
) -> dict[str, Any] | None:
    """Anthropic 文档中描述的工作负载身份联合配置.

    这里没有 SDK：只报告配置，由调用方抛出明确错误，
    而不是静默回退到未认证请求。
    """
    if model["provider"] != "anthropic" or has_request_auth(api_key, headers):
        return None
    federation_rule_id = get_provider_env_value("ANTHROPIC_FEDERATION_RULE_ID", env)
    organization_id = get_provider_env_value("ANTHROPIC_ORGANIZATION_ID", env)
    identity_token_file = get_provider_env_value("ANTHROPIC_IDENTITY_TOKEN_FILE", env)
    if not federation_rule_id or not organization_id or not identity_token_file:
        return None
    return {
        "organization_id": organization_id,
        "workspace_id": get_provider_env_value("ANTHROPIC_WORKSPACE_ID", env),
        "authentication": {
            "type": "oidc_federation",
            "federation_rule_id": federation_rule_id,
            "service_account_id": get_provider_env_value(
                "ANTHROPIC_SERVICE_ACCOUNT_ID", env
            ),
            "identity_token": {"source": "file", "path": identity_token_file},
        },
    }


@dataclass
class AnthropicClientConfig:
    """构造 Anthropic HTTP 客户端所需的固定参数集合."""

    base_url: str
    headers: dict[str, str]
    is_o_auth_token: bool = False


def merge_headers(*header_sources: Mapping[str, str | None] | None) -> dict[str, str]:
    merged: dict[str, str | None] = {}
    for headers in header_sources:
        if headers:
            merged.update(headers)
    return {key: value for key, value in merged.items() if value is not None}


def create_client(
    model: Model[Literal["anthropic-messages"]],
    api_key: str | None,
    options_headers: ProviderHeaders | None = None,
    dynamic_headers: dict[str, str] | None = None,
    session_id: str | None = None,
    identity: ClientIdentity | None = None,
) -> AnthropicClientConfig:
    """替代 Anthropic SDK 客户端的请求头/鉴权配置."""
    # Copilot：Bearer 鉴权。
    if model["provider"] == "github-copilot":
        return AnthropicClientConfig(
            model["baseUrl"],
            merge_headers(
                get_identity_headers(model, identity),
                {
                    "accept": "application/json",
                    "anthropic-dangerous-direct-browser-access": "true",
                },
                model.get("headers"),
                dynamic_headers,
                options_headers,
            ),
            is_o_auth_token=False,
        )

    # OAuth：Bearer 鉴权，使用 Claude Code 身份头而非客户端身份。
    if api_key and is_o_auth_token(api_key):
        return AnthropicClientConfig(
            model["baseUrl"],
            merge_headers(
                {
                    "accept": "application/json",
                    "anthropic-dangerous-direct-browser-access": "true",
                    "user-agent": f"claude-cli/{claude_code_version}",
                    "x-app": "cli",
                },
                model.get("headers"),
                options_headers,
            ),
            is_o_auth_token=True,
        )

    # API key 或由请求头提供的鉴权。
    compat = get_anthropic_compat(model)
    session_affinity_headers: dict[str, str] = {}
    if session_id and compat["sendSessionAffinityHeaders"]:
        header = (
            "x-session-id"
            if compat.get("sessionAffinityFormat") == "openrouter"
            else "x-session-affinity"
        )
        session_affinity_headers[header] = session_id
    return AnthropicClientConfig(
        model["baseUrl"],
        merge_headers(
            get_identity_headers(model, identity),
            {
                "accept": "application/json",
                "anthropic-dangerous-direct-browser-access": "true",
            },
            session_affinity_headers,
            model.get("headers"),
            options_headers,
        ),
        is_o_auth_token=False,
    )

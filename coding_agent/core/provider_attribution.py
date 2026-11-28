"""Provider attribution/session headers."""

from typing import Any, Protocol
from urllib.parse import urlparse

from ai.types import Model

from .telemetry import is_install_telemetry_enabled

OPENROUTER_HOST = "openrouter.ai"
NVIDIA_NIM_HOST = "integrate.api.nvidia.com"
CLOUDFLARE_API_HOST = "api.cloudflare.com"
CLOUDFLARE_AI_GATEWAY_HOST = "gateway.ai.cloudflare.com"
OPENCODE_HOST = "opencode.ai"
VERCEL_GATEWAY_HOST = "ai-gateway.vercel.sh"


class _SettingsSource(Protocol):
    def get_enable_install_telemetry(self) -> bool: ...


def matches_host(base_url: str, expected_host: str) -> bool:
    try:
        return urlparse(base_url).hostname == expected_host
    except ValueError:
        return False


def is_open_router_model(model: Model) -> bool:
    return model.get("provider") == "openrouter" or OPENROUTER_HOST in model.get(
        "baseUrl", ""
    )


def is_nvidia_nim_model(model: Model) -> bool:
    return model.get("provider") == "nvidia" or matches_host(
        model.get("baseUrl", ""), NVIDIA_NIM_HOST
    )


def is_cloudflare_model(model: Model) -> bool:
    return (
        model.get("provider") in ("cloudflare-workers-ai", "cloudflare-ai-gateway")
        or matches_host(model.get("baseUrl", ""), CLOUDFLARE_API_HOST)
        or matches_host(model.get("baseUrl", ""), CLOUDFLARE_AI_GATEWAY_HOST)
    )


def is_vercel_gateway_model(model: Model) -> bool:
    return model.get("provider") == "vercel-ai-gateway" or matches_host(
        model.get("baseUrl", ""), VERCEL_GATEWAY_HOST
    )


def get_default_attribution_headers(
    model: Model,
    settings_manager: _SettingsSource,
) -> dict[str, str] | None:
    if not is_install_telemetry_enabled(settings_manager):
        return None

    if is_open_router_model(model):
        return {
            "HTTP-Referer": "https://pi.dev",
            "X-OpenRouter-Title": "seed",
            "X-OpenRouter-Categories": "cli-agent",
        }

    if is_nvidia_nim_model(model):
        return {
            "X-BILLING-INVOKE-ORIGIN": "Seed",
        }

    if is_cloudflare_model(model):
        return {
            "User-Agent": "seed-coding-agent",
        }

    if is_vercel_gateway_model(model):
        return {
            "http-referer": "https://pi.dev",
            "x-title": "seed",
        }

    return None


def get_session_headers(model: Model, session_id: str | None) -> dict[str, str] | None:
    if not session_id:
        return None
    if (
        model.get("provider") != "opencode"
        and model.get("provider") != "opencode-go"
        and not matches_host(model.get("baseUrl", ""), OPENCODE_HOST)
    ):
        return None
    return {"x-opencode-session": session_id, "x-opencode-client": "seed"}


def merge_provider_attribution_headers(
    model: Model,
    settings_manager: _SettingsSource,
    session_id: str | None,
    *header_sources: dict[str, Any] | None,
) -> dict[str, str] | None:
    merged: dict[str, str] = {
        **(get_session_headers(model, session_id) or {}),
        **(get_default_attribution_headers(model, settings_manager) or {}),
    }

    for headers in header_sources:
        if headers:
            merged.update(headers)

    return merged if merged else None

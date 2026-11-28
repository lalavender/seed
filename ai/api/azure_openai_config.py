"""Azure models ship without a ``baseUrl``: one resource per user, resolved per
request from options, environment, or the model.
"""

from urllib.parse import urlsplit, urlunsplit

from ..types import StreamOptions
from ..utils.provider_env import get_provider_env_value

DEFAULT_AZURE_API_VERSION = "v1"


class AzureEndpointOptions(StreamOptions, total=False):
    azureApiVersion: str
    azureResourceName: str
    azureBaseUrl: str
    azureDeploymentName: str


def parse_deployment_name_map(value: str | None) -> dict[str, str]:
    mapping: dict[str, str] = {}
    if not value:
        return mapping
    for entry in value.split(","):
        trimmed = entry.strip()
        if not trimmed:
            continue
        model_id, _, deployment_name = trimmed.partition("=")
        if not model_id or not deployment_name:
            continue
        mapping[model_id.strip()] = deployment_name.strip()
    return mapping


def resolve_deployment_name(
    model: dict[str, str], options: AzureEndpointOptions | None = None
) -> str:
    options = options or {}
    if azure_deployment_name_value := options.get("azureDeploymentName"):
        return azure_deployment_name_value
    mapped_deployment = parse_deployment_name_map(
        get_provider_env_value("AZURE_OPENAI_DEPLOYMENT_NAME_MAP", options.get("env"))
    ).get(model["id"])
    return mapped_deployment or model["id"]


def normalize_azure_base_url(base_url: str) -> str:
    trimmed = base_url.strip().rstrip("/")
    try:
        parts = urlsplit(trimmed)
    except ValueError:
        raise RuntimeError(f"Invalid Azure OpenAI base URL: {base_url}") from None
    if not parts.scheme or not parts.netloc:
        raise RuntimeError(f"Invalid Azure OpenAI base URL: {base_url}")

    hostname = parts.hostname or ""
    is_azure_host = hostname.endswith(
        (".openai.azure.com", ".cognitiveservices.azure.com", ".ai.azure.com")
    )
    normalized_path = parts.path.rstrip("/")

    # Ensure Azure hosts have /openai/v1 as base path so requests append
    # /deployments/<model>/... and ?api-version=v1 correctly.
    if is_azure_host and normalized_path in (
        "",
        "/",
        "/openai",
        "/openai/v1/responses",
    ):
        parts = parts._replace(path="/openai/v1", query="")

    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, parts.query, parts.fragment)
    ).rstrip("/")


def build_default_base_url(resource_name: str) -> str:
    return f"https://{resource_name}.openai.azure.com/openai/v1"


def resolve_azure_base_url(
    model: dict[str, str], options: AzureEndpointOptions | None = None
) -> str:
    options = options or {}
    base_url = (
        (options.get("azureBaseUrl") or "").strip()
        or (
            get_provider_env_value("AZURE_OPENAI_BASE_URL", options.get("env")) or ""
        ).strip()
        or None
    )
    resource_name = options.get("azureResourceName") or get_provider_env_value(
        "AZURE_OPENAI_RESOURCE_NAME", options.get("env")
    )

    resolved_base_url = base_url
    if not resolved_base_url and resource_name:
        resolved_base_url = build_default_base_url(resource_name)
    if not resolved_base_url and model.get("baseUrl"):
        resolved_base_url = model["baseUrl"]
    if not resolved_base_url:
        raise RuntimeError(
            "Azure OpenAI base URL is required. Set AZURE_OPENAI_BASE_URL or "
            "AZURE_OPENAI_RESOURCE_NAME, or pass azureBaseUrl, azureResourceName, or model.baseUrl."
        )
    return normalize_azure_base_url(resolved_base_url)


def resolve_azure_config(
    model: dict[str, str], options: AzureEndpointOptions | None = None
) -> dict[str, str]:
    options = options or {}
    return {
        "baseUrl": resolve_azure_base_url(model, options),
        "apiVersion": (
            options.get("azureApiVersion")
            or get_provider_env_value("AZURE_OPENAI_API_VERSION", options.get("env"))
            or DEFAULT_AZURE_API_VERSION
        ),
    }


__all__ = [
    "DEFAULT_AZURE_API_VERSION",
    "AzureEndpointOptions",
    "build_default_base_url",
    "normalize_azure_base_url",
    "parse_deployment_name_map",
    "resolve_azure_base_url",
    "resolve_azure_config",
    "resolve_deployment_name",
]

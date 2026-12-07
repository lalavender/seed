"""Google Vertex AI 适配器。通过 ``httpx`` SSE 构建 Vertex REST 请求，并使用 Vertex API key（Express 模式）或 Application Default Credentials 鉴权."""

import re
from typing import Any, Literal, TypedDict, cast
from urllib.parse import urlsplit

from ...types import (
    Model,
    ProviderEnv,
    ProviderHeaders,
    SimpleStreamOptions,
    StreamOptions,
    TranscriptContext,
)
from ...utils.google_auth import get_google_access_token
from ...utils.http import provider_headers_to_record
from ...utils.identity import ClientIdentity, get_identity_headers
from ...utils.model_support import get_provider_env_value
from ...utils.streaming import AssistantMessageEventStream
from .shared import (
    GoogleApiThinkingLevel,
)
from .stream import (
    GoogleProtocol,
)
from .stream import (
    build_params as _build_params,
)
from .stream import (
    get_google_budget as get_google_budget,
)
from .stream import (
    stream as _stream,
)
from .stream import (
    stream_simple as _stream_simple,
)
from .stream import (
    to_request_body as to_request_body,
)
from .stream import (
    tool_call_counter as tool_call_counter,
)

API_VERSION = "v1"
GCP_VERTEX_CREDENTIALS_MARKER = "gcp-vertex-credentials"
#: Express 模式端点，也用于 ``global`` 位置。
DEFAULT_BASE_URL = "https://aiplatform.googleapis.com"
#: 使用多区域 ``rep`` 端点的位置。
MULTI_REGIONAL_LOCATIONS = ("us", "eu")


class GoogleVertexThinkingOptions(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    enabled: bool
    # -1 表示动态，0 表示禁用。
    budgetTokens: int
    level: GoogleApiThinkingLevel


class GoogleVertexOptions(StreamOptions, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    toolChoice: Literal["auto", "none", "any"]
    thinking: GoogleVertexThinkingOptions
    project: str
    location: str


class GoogleVertexClient(TypedDict):
    """一次请求解析后的端点和请求头."""

    baseUrl: str
    # 当自定义 base URL 已包含版本段时为空。
    apiVersion: str
    # ``projects/<project>/locations/<location>``；Express 模式以及
    # 自定义 base URL 时为空，此时把 base URL 视为集合根。
    projectPath: str
    headers: dict[str, str]


def _build_headers(
    model: Model[Literal["google-vertex"]],
    options_headers: ProviderHeaders | None,
    identity: ClientIdentity | None,
) -> dict[str, str]:
    headers = provider_headers_to_record(
        get_identity_headers(model, identity), model.get("headers"), options_headers
    )
    return dict(headers or {})


def _has_header(headers: dict[str, str], name: str) -> bool:
    lowered = name.lower()
    return any(key.lower() == lowered for key in headers)


async def create_client(
    model: Model[Literal["google-vertex"]],
    project: str,
    location: str,
    options_headers: ProviderHeaders | None = None,
    env: ProviderEnv | None = None,
    identity: ClientIdentity | None = None,
) -> GoogleVertexClient:
    """使用 Application Default Credentials 鉴权的 Vertex 客户端."""
    access_token = await get_google_access_token(env)
    base_url, api_version, project_path = _resolve_endpoint(model, project, location)
    headers = _build_headers(model, options_headers, identity)
    # SDK 只添加调用方未设置的鉴权请求头。
    if not _has_header(headers, "authorization"):
        headers["Authorization"] = f"Bearer {access_token}"
    return GoogleVertexClient(
        baseUrl=base_url,
        apiVersion=api_version,
        projectPath=project_path,
        headers=headers,
    )


def create_client_with_api_key(
    model: Model[Literal["google-vertex"]],
    api_key: str,
    options_headers: ProviderHeaders | None = None,
    identity: ClientIdentity | None = None,
) -> GoogleVertexClient:
    """Express 模式下使用 API key 鉴权的 Vertex 客户端."""
    base_url, api_version, project_path = _resolve_endpoint(model, None, None)
    headers = _build_headers(model, options_headers, identity)
    if not _has_header(headers, "x-goog-api-key"):
        headers["x-goog-api-key"] = api_key
    return GoogleVertexClient(
        baseUrl=base_url,
        apiVersion=api_version,
        projectPath=project_path,
        headers=headers,
    )


def _resolve_endpoint(
    model: Model[Literal["google-vertex"]],
    project: str | None,
    location: str | None,
) -> tuple[str, str, str]:
    """请求的 ``(baseUrl, apiVersion, projectPath)``，与 SDK 构建方式一致."""
    base_url = resolve_custom_base_url(model.get("baseUrl") or "")
    api_version = API_VERSION
    if base_url is not None:
        # ResourceScope.COLLECTION：base URL 已经是集合根，因此
        # 不前置 project/location 段。
        if base_url_includes_api_version(base_url):
            api_version = ""
        return base_url.rstrip("/"), api_version, ""

    if project is not None and location is not None:
        return (
            _vertex_base_url_for_location(location),
            api_version,
            f"projects/{project}/locations/{location}",
        )
    return DEFAULT_BASE_URL, api_version, ""


def _vertex_base_url_for_location(location: str) -> str:
    if location == "global":
        return DEFAULT_BASE_URL
    if location in MULTI_REGIONAL_LOCATIONS:
        return f"https://aiplatform.{location}.rep.googleapis.com"
    return f"https://{location}-aiplatform.googleapis.com"


def resolve_custom_base_url(base_url: str) -> str | None:
    trimmed = (base_url or "").strip()
    if not trimmed or "{location}" in trimmed:
        return None
    return trimmed


def base_url_includes_api_version(base_url: str) -> bool:
    try:
        url = urlsplit(base_url)
        return any(
            re.fullmatch(r"v\d+(?:beta\d*)?", part) for part in url.path.split("/")
        )
    except ValueError:
        return re.search(r"(?:^|/)v\d+(?:beta\d*)?(?:/|$)", base_url) is not None


def build_request_url(client: GoogleVertexClient, model_id: str) -> str:
    """一次请求的 ``streamGenerateContent`` URL."""
    model_path = to_vertex_model_path(model_id)
    segments = [client["baseUrl"]]
    if client["apiVersion"]:
        segments.append(client["apiVersion"])
    if client["projectPath"] and not model_path.startswith("projects/"):
        segments.append(client["projectPath"])
    segments.append(f"{model_path}:streamGenerateContent?alt=sse")
    return "/".join(segments)


def to_vertex_model_path(model_id: str) -> str:
    """SDK 从模型 ID 推导出的模型资源路径."""
    if not model_id or ".." in model_id or "?" in model_id or "&" in model_id:
        raise RuntimeError("invalid model parameter")
    if model_id.startswith(("publishers/", "projects/", "models/")):
        return model_id
    if "/" in model_id:
        publisher, _, model = model_id.partition("/")
        return f"publishers/{publisher}/models/{model}"
    return f"publishers/google/models/{model_id}"


def resolve_api_key(options: GoogleVertexOptions | None = None) -> str | None:
    api_key = (options or {}).get("apiKey")
    trimmed = api_key.strip() if isinstance(api_key, str) else ""
    if (
        not trimmed
        or trimmed == GCP_VERTEX_CREDENTIALS_MARKER
        or is_placeholder_api_key(trimmed)
    ):
        return None
    return trimmed


def is_placeholder_api_key(api_key: str) -> bool:
    return re.fullmatch(r"<[^>]+>", api_key) is not None


def resolve_project(options: GoogleVertexOptions | None = None) -> str:
    options = options or {}
    project = (
        options.get("project")
        or get_provider_env_value("GOOGLE_CLOUD_PROJECT", options.get("env"))
        or get_provider_env_value("GCLOUD_PROJECT", options.get("env"))
    )
    if not project:
        raise RuntimeError(
            "Vertex AI requires a project ID. Set GOOGLE_CLOUD_PROJECT/GCLOUD_PROJECT "
            "or pass project in options."
        )
    return project


def resolve_location(options: GoogleVertexOptions | None = None) -> str:
    options = options or {}
    location = options.get("location") or get_provider_env_value(
        "GOOGLE_CLOUD_LOCATION", options.get("env")
    )
    if not location:
        raise RuntimeError(
            "Vertex AI requires a location. Set GOOGLE_CLOUD_LOCATION or pass location in options."
        )
    return location


VERTEX_PROTOCOL = GoogleProtocol(
    api="google-vertex",
    error_label="Google Vertex",
    automatic_continuation=False,
    requires_api_key=False,
)


def build_params(
    model: Model[Literal["google-vertex"]],
    context: TranscriptContext,
    options: GoogleVertexOptions | None = None,
) -> dict[str, Any]:
    """构建 ``GenerateContentParameters`` 形状（包含 ``config``）."""
    return _build_params(
        cast("Model[Any]", model),
        context,
        cast("dict[str, Any] | None", options),
        VERTEX_PROTOCOL.automatic_continuation,
    )


async def _request_for(
    model: Model[Any], options: dict[str, Any]
) -> tuple[str, dict[str, str]]:
    vertex_options = cast("GoogleVertexOptions | None", options)
    api_key = resolve_api_key(vertex_options)
    client = (
        create_client_with_api_key(
            cast("Model[Literal['google-vertex']]", model),
            api_key,
            options.get("headers"),
            options.get("identity"),
        )
        if api_key
        else await create_client(
            cast("Model[Literal['google-vertex']]", model),
            resolve_project(vertex_options),
            resolve_location(vertex_options),
            options.get("headers"),
            options.get("env"),
            options.get("identity"),
        )
    )
    url = build_request_url(client, model["id"])
    return url, {**client["headers"], "content-type": "application/json"}


def stream(
    model: Model[Literal["google-vertex"]],
    context: TranscriptContext,
    options: GoogleVertexOptions | None = None,
) -> AssistantMessageEventStream:
    """流式传输 Vertex AI 响应."""
    return _stream(
        cast("Model[Any]", model),
        context,
        cast("dict[str, Any] | None", options),
        VERTEX_PROTOCOL,
        _request_for,
    )


def stream_simple(
    model: Model[Literal["google-vertex"]],
    context: TranscriptContext,
    options: SimpleStreamOptions | None = None,
) -> AssistantMessageEventStream:
    return _stream_simple(
        cast("Model[Any]", model),
        context,
        options,
        VERTEX_PROTOCOL,
        _request_for,
    )

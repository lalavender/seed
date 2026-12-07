"""Google Generative AI（Gemini API）适配器.

协议差异只在端点与鉴权；请求构建、SSE 解析和事件流由
:mod:`ai.api.google_stream` 统一实现。
"""

from typing import Any, Literal, TypedDict, cast

from ...types import (
    Model,
    ProviderHeaders,
    SimpleStreamOptions,
    StreamOptions,
    TranscriptContext,
)
from ...utils.http import provider_headers_to_record
from ...utils.identity import ClientIdentity, get_identity_headers
from ...utils.streaming import AssistantMessageEventStream
from .shared import GoogleApiThinkingLevel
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

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


class GoogleThinkingOptions(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    enabled: bool
    # -1 表示动态，0 表示禁用。
    budgetTokens: int
    level: GoogleApiThinkingLevel


class GoogleOptions(StreamOptions, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    toolChoice: Literal["auto", "none", "any"]
    thinking: GoogleThinkingOptions


class GoogleClientConfig(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    baseUrl: str
    headers: dict[str, str]


GOOGLE_PROTOCOL = GoogleProtocol(
    api="google-generative-ai",
    error_label="Google",
    automatic_continuation=True,
)


def create_client(
    model: Model[Literal["google-generative-ai"]],
    api_key: str | None = None,
    options_headers: ProviderHeaders | None = None,
    identity: ClientIdentity | None = None,
) -> GoogleClientConfig:
    # 始终发送身份/模型/请求头；``model.baseUrl`` 已
    # 包含版本路径，因此不再追加 api-version 后缀。
    headers = provider_headers_to_record(
        get_identity_headers(model, identity), model.get("headers"), options_headers
    )
    return GoogleClientConfig(
        baseUrl=model.get("baseUrl") or DEFAULT_BASE_URL,
        headers={**(headers or {}), "x-goog-api-key": api_key or ""},
    )


def build_params(
    model: Model[Literal["google-generative-ai"]],
    context: TranscriptContext,
    options: GoogleOptions | None = None,
) -> dict[str, Any]:
    """构建 ``GenerateContentParameters`` 形状（包含 ``config``）."""
    return _build_params(
        cast("Model[Any]", model),
        context,
        cast("dict[str, Any] | None", options),
        GOOGLE_PROTOCOL.automatic_continuation,
    )


async def _request_for(
    model: Model[Any], options: dict[str, Any]
) -> tuple[str, dict[str, str]]:
    api_key = options.get("apiKey")
    if not api_key:
        raise RuntimeError(f"No API key for provider: {model['provider']}")
    client = create_client(
        cast("Model[Literal['google-generative-ai']]", model),
        api_key,
        options.get("headers"),
        options.get("identity"),
    )
    url = (
        client["baseUrl"].rstrip("/")
        + f"/models/{model['id']}:streamGenerateContent?alt=sse"
    )
    return url, {**client["headers"], "content-type": "application/json"}


def stream(
    model: Model[Literal["google-generative-ai"]],
    context: TranscriptContext,
    options: GoogleOptions | None = None,
) -> AssistantMessageEventStream:
    """流式传输 Gemini 响应."""
    return _stream(
        cast("Model[Any]", model),
        context,
        cast("dict[str, Any] | None", options),
        GOOGLE_PROTOCOL,
        _request_for,
    )


def stream_simple(
    model: Model[Literal["google-generative-ai"]],
    context: TranscriptContext,
    options: SimpleStreamOptions | None = None,
) -> AssistantMessageEventStream:
    return _stream_simple(
        cast("Model[Any]", model),
        context,
        options,
        GOOGLE_PROTOCOL,
        _request_for,
    )

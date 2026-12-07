"""Google 协议适配器组；按 model.api 分派到具体实现."""

from typing import Any, cast

from ...types import (
    AssistantMessageEventStream,
    Model,
    SimpleStreamOptions,
    StreamOptions,
    TranscriptContext,
)
from . import generative_ai, vertex

_MODULES: dict[str, Any] = {
    "google-generative-ai": generative_ai,
    "google-vertex": vertex,
}


def _module(model: Model[Any]) -> Any:
    module = _MODULES.get(model["api"])
    if module is None:
        raise RuntimeError(f"Unsupported Google API: {model['api']}")
    return module


def stream(
    model: Model[Any],
    context: TranscriptContext,
    options: StreamOptions | None = None,
) -> AssistantMessageEventStream:
    """按 model.api 启动 Google 协议流式请求."""
    return cast(
        "AssistantMessageEventStream", _module(model).stream(model, context, options)
    )


def stream_simple(
    model: Model[Any],
    context: TranscriptContext,
    options: SimpleStreamOptions | None = None,
) -> AssistantMessageEventStream:
    """按 model.api 启动 Google 简单流式请求."""
    return cast(
        "AssistantMessageEventStream",
        _module(model).stream_simple(model, context, options),
    )

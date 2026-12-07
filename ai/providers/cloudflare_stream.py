"""Cloudflare Workers AI 流式响应辅助函数."""

from typing import Any

from ..types import (
    ClassifierApi,
    ClassifierContext,
    ClassifierModel,
    ClassifierOptions,
    ClassifierResult,
    ProviderClassifier,
    ProviderEnv,
    ProviderStreams,
)

CLOUDFLARE_ACCOUNT_ID = "CLOUDFLARE_ACCOUNT_ID"
CLOUDFLARE_GATEWAY_ID = "CLOUDFLARE_GATEWAY_ID"


def resolve_cloudflare_model(model: Any, env: ProviderEnv | None) -> Any:
    """把 ``model.baseUrl`` 中的 account/gateway 占位符实体化."""
    if not env:
        return model
    base_url = model["baseUrl"]
    for name in (CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_GATEWAY_ID):
        placeholder = "{" + name + "}"
        base_url = base_url.replace(placeholder, env.get(name, placeholder))
    return model if base_url == model["baseUrl"] else {**model, "baseUrl": base_url}


class _CloudflareStreams:
    def __init__(self, streams: ProviderStreams) -> None:
        self._streams = streams

    def stream(self, model: Any, context: Any, options: Any = None) -> Any:
        env = (options or {}).get("env")
        return self._streams.stream(
            resolve_cloudflare_model(model, env), context, options
        )

    def stream_simple(self, model: Any, context: Any, options: Any = None) -> Any:
        env = (options or {}).get("env")
        return self._streams.stream_simple(
            resolve_cloudflare_model(model, env), context, options
        )


def cloudflare_streams(streams: ProviderStreams) -> ProviderStreams:
    """包装 API 实现，使 Cloudflare 占位符在分发前解析."""
    return _CloudflareStreams(streams)


class _CloudflareClassifier:
    def __init__(self, classifier: ProviderClassifier) -> None:
        self._classifier = classifier

    async def classify(
        self,
        model: ClassifierModel[ClassifierApi],
        context: ClassifierContext,
        options: ClassifierOptions | None = None,
    ) -> ClassifierResult:
        env = (options or {}).get("env")
        return await self._classifier.classify(
            resolve_cloudflare_model(model, env), context, options
        )


def cloudflare_classifier(classifier: ProviderClassifier) -> ProviderClassifier:
    """:func:`cloudflareStreams` 的 Classifier 对应实现."""
    return _CloudflareClassifier(classifier)

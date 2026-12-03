"""TypeSafe 原生 System One 协议。OpenRouter 提供相同协议，因此两个 provider 使用同一 API、不同 base URL。"""

from typing import Any

from ..types import (
    ClassifierApi,
    ClassifierContext,
    ClassifierModel,
    ClassifierOptions,
    ClassifierResult,
)
from .system_one_shared import (
    SystemOneTransport,
    SystemOneWireRequest,
    classify_system_one,
    is_record,
)


def _url(model: ClassifierModel[ClassifierApi]) -> str:
    return f"{model['baseUrl'].rstrip('/')}/systemone"


def _payload(
    model: ClassifierModel[ClassifierApi], request: SystemOneWireRequest
) -> Any:
    return {"model": model["id"], **request}


def _output(body: object) -> dict[str, object]:
    if not is_record(body):
        raise RuntimeError("System One API returned an unexpected response")
    return body


TRANSPORT: SystemOneTransport = {
    "api": "typesafe-system-one",
    "label": "System One API",
    "url": _url,
    "payload": _payload,
    "output": _output,
}


async def classify(
    model: ClassifierModel[ClassifierApi],
    context: ClassifierContext,
    options: ClassifierOptions | None = None,
) -> ClassifierResult:
    """TypeSafe System One 分类，``bool`` 映射为线格式的 ``noul``。"""
    return await classify_system_one(TRANSPORT, model, context, options)

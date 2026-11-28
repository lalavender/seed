"""

TypeSafe's native System One protocol. OpenRouter serves the same protocol, so
both providers use this API with different base URLs.
"""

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
    """TypeSafe System One classification with ``bool`` mapped to wire-level ``noul``."""
    return await classify_system_one(TRANSPORT, model, context, options)

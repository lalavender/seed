"""System One models on the Workers AI REST endpoint. Third-party models wrap the
output in a Cloudflare run record; Cloudflare-hosted models return it directly.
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

LABEL = "Cloudflare Workers AI"


def _cloudflare_error_message(errors: Any) -> str:
    if isinstance(errors, list):
        messages = [
            error["message"]
            for error in errors
            if is_record(error) and isinstance(error.get("message"), str)
        ]
        if messages:
            return f"{LABEL} error: " + "; ".join(messages)
    return f"{LABEL} request failed"


def _url(model: ClassifierModel[ClassifierApi]) -> str:
    return f"{model['baseUrl'].rstrip('/')}/run"


def _payload(
    model: ClassifierModel[ClassifierApi], request: SystemOneWireRequest
) -> Any:
    return {"model": model["id"], "input": request}


def _output(body: Any) -> dict[str, Any]:
    if not is_record(body):
        raise RuntimeError(f"{LABEL} returned an unexpected response")
    if body.get("success") is False:
        raise RuntimeError(_cloudflare_error_message(body.get("errors")))
    result = body.get("result")
    if not is_record(result):
        raise RuntimeError(f"{LABEL} returned an unexpected response")
    if "answers" in result:
        return result
    if result.get("state") != "Completed":
        raise RuntimeError(
            f"{LABEL} run did not complete (state: {result.get('state')})"
        )
    nested = result.get("result")
    if not is_record(nested):
        raise RuntimeError(f"{LABEL} returned an unexpected response")
    return nested


TRANSPORT: SystemOneTransport = {
    "api": "cloudflare-workers-ai-system-one",
    "label": LABEL,
    "url": _url,
    "payload": _payload,
    "output": _output,
}


async def classify(
    model: ClassifierModel[ClassifierApi],
    context: ClassifierContext,
    options: ClassifierOptions | None = None,
) -> ClassifierResult:
    """Cloudflare Workers AI System One classification."""
    return await classify_system_one(TRANSPORT, model, context, options)

"""

The TypeSafe System One classifier protocol: one POST per classification, with
the transport describing the service-specific URL, envelope, and output shape.
"""

import time
from collections.abc import Callable
from typing import Any, TypedDict, TypeGuard, cast

import httpx

from ..model.models_cost import calculate_cost
from ..types import (
    ClassifierAnswer,
    ClassifierApi,
    ClassifierContext,
    ClassifierModel,
    ClassifierOptions,
    ClassifierResult,
    ProviderHeaders,
    Usage,
)
from ..utils.error_body import format_provider_error, normalize_provider_error
from ..utils.headers import provider_headers_to_record
from ..utils.http import request as http_request
from ..utils.provider_retry import ProviderRetryOptions, retry_provider_request
from .core.transport import HttpStatusError

DEFAULT_MAX_RETRIES = 2


class SystemOneWireRequest(TypedDict):
    """TypeSafe System One request body without the transport-specific envelope."""

    state: dict[str, Any]
    questions: dict[str, Any]


class SystemOneTransport(TypedDict):
    """Differences between services that serve System One models."""

    # Classifier API implemented by this transport.
    api: ClassifierApi
    # Service name used in error messages.
    label: str
    # Absolute request URL.
    url: Callable[[ClassifierModel[ClassifierApi]], str]
    # Wraps the System One request in the service's request envelope.
    payload: Callable[[ClassifierModel[ClassifierApi], SystemOneWireRequest], Any]
    # Extracts the System One output (``{answers, usage}``) from the response envelope.
    output: Callable[[Any], dict[str, Any]]


def is_record(value: Any) -> TypeGuard[dict[str, Any]]:
    return isinstance(value, dict)


def _required_number(label: str, value: Any, field: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise TypeError(f"{label} returned an invalid {field}")
    return float(value)


def _probabilities(label: str, value: Any, id: str) -> dict[str, float]:
    if not is_record(value):
        raise RuntimeError(f"{label} returned invalid probabilities for {id}")
    return {
        key: _required_number(label, probability, f"probability for {id}.{key}")
        for key, probability in value.items()
    }


def parse_answers(
    label: str, value: Any, context: ClassifierContext
) -> dict[str, ClassifierAnswer]:
    if not is_record(value):
        raise RuntimeError(f"{label} returned an unexpected response")
    answers: dict[str, ClassifierAnswer] = {}
    for id, question in context["questions"].items():
        answer = value.get(id)
        if not is_record(answer):
            raise RuntimeError(f"{label} did not return an answer for {id}")
        if question["type"] == "choice":
            if answer.get("type") != "choice" or not isinstance(
                answer.get("choice"), str
            ):
                raise RuntimeError(f"{label} did not return a choice answer for {id}")
            answers[id] = {
                "type": "choice",
                "choice": answer["choice"],
                "probabilities": _probabilities(label, answer.get("probabilities"), id),
                "confidence": _required_number(
                    label, answer.get("confidence"), f"confidence for {id}"
                ),
            }
        elif question["type"] == "score":
            if answer.get("type") != "score":
                raise RuntimeError(f"{label} did not return a score answer for {id}")
            answers[id] = {
                "type": "score",
                "score": _required_number(
                    label, answer.get("score"), f"score for {id}"
                ),
                "confidence": _required_number(
                    label, answer.get("confidence"), f"confidence for {id}"
                ),
            }
        else:
            if answer.get("type") != "noul":
                raise RuntimeError(f"{label} did not return a bool answer for {id}")
            answers[id] = {
                "type": "bool",
                "probability": _required_number(
                    label, answer.get("noul"), f"probability for {id}"
                ),
            }
    return answers


def _token_count(value: Any) -> int:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return int(value)
    return 0


def parse_usage(value: Any, model: ClassifierModel[ClassifierApi]) -> Usage | None:
    """Usage from System One's ``{input_tokens, output_tokens}``, priced like chat usage."""
    if not is_record(value) or (
        value.get("input_tokens") is None and value.get("output_tokens") is None
    ):
        return None
    input_tokens = _token_count(value.get("input_tokens"))
    output_tokens = _token_count(value.get("output_tokens"))
    usage: Usage = {
        "input": input_tokens,
        "output": output_tokens,
        "cacheRead": 0,
        "cacheWrite": 0,
        "totalTokens": input_tokens + output_tokens,
        "cost": {
            "input": 0,
            "output": 0,
            "cacheRead": 0,
            "cacheWrite": 0,
            "total": 0,
        },
    }
    calculate_cost(cast("Any", model), usage)
    return usage


def wire_request(context: ClassifierContext) -> SystemOneWireRequest:
    """Map public ``bool`` questions to TypeSafe's wire-level ``noul`` type."""
    questions: dict[str, Any] = {}
    for id, question in context["questions"].items():
        if question["type"] == "bool":
            questions[id] = {**question, "type": "noul"}
        else:
            questions[id] = question
    return {"state": context["state"], "questions": questions}


def request_headers(
    model: ClassifierModel[ClassifierApi],
    api_key: str,
    options_headers: ProviderHeaders | None = None,
) -> dict[str, str]:
    return (
        provider_headers_to_record(
            {"authorization": f"Bearer {api_key}", "content-type": "application/json"},
            model.get("headers"),
            options_headers,
        )
        or {}
    )


async def _maybe_await(value: Any) -> Any:
    if hasattr(value, "__await__"):
        return await value
    return value


async def classify_system_one(
    transport: SystemOneTransport,
    model: ClassifierModel[ClassifierApi],
    context: ClassifierContext,
    options: ClassifierOptions | None,
) -> ClassifierResult:
    """Run one System One classification over ``transport``."""
    options = options or {}
    output: ClassifierResult = {
        "api": model["api"],
        "provider": model["provider"],
        "model": model["id"],
        "answers": {},
        "stopReason": "stop",
        "timestamp": int(time.time() * 1000),
    }

    try:
        if model["api"] != transport["api"]:
            raise RuntimeError(f"Unsupported classifier API: {model['api']}")
        api_key = options.get("apiKey")
        if not api_key:
            raise RuntimeError(f"No API key for provider: {model['provider']}")
        label = transport["label"]
        url = transport["url"](model)
        payload: Any = transport["payload"](model, wire_request(context))
        on_payload = options.get("onPayload")
        if on_payload is not None:
            transformed = await _maybe_await(on_payload(payload, model))
            if transformed is not None:
                payload = transformed

        timeout_ms = options.get("timeoutMs")
        headers = request_headers(model, api_key, options.get("headers"))

        async def send() -> Any:
            try:
                response = await http_request(
                    "POST",
                    url,
                    json_body=payload,
                    headers=headers,
                    signal=options.get("signal"),
                    timeout_ms=float(timeout_ms or 30_000),
                )
            except httpx.TimeoutException as error:
                raise RuntimeError(
                    f"Request timed out after {timeout_ms or 30_000}ms"
                ) from error
            if not response.ok:
                raise HttpStatusError(
                    response.status,
                    response.text,
                    response.headers,
                    url,
                    response.status_text,
                )
            return response

        retry_options: ProviderRetryOptions = {}
        max_retries = options.get("maxRetries")
        retry_options["maxRetries"] = (
            DEFAULT_MAX_RETRIES if max_retries is None else max_retries
        )
        if (max_retry_delay_ms_value := options.get("maxRetryDelayMs")) is not None:
            retry_options["maxRetryDelayMs"] = max_retry_delay_ms_value
        if (signal_value := options.get("signal")) is not None:
            retry_options["signal"] = signal_value
        response = await retry_provider_request(send, retry_options)

        on_response = options.get("onResponse")
        if on_response is not None:
            on_response(
                {"status": response.status, "headers": response.headers or {}},
                model,
            )

        result = transport["output"](response.body)
        # Set before parsing answers: a request with malformed answers was still billed.
        usage = parse_usage(result.get("usage"), model)
        if usage is not None:
            output["usage"] = usage
        output["answers"] = parse_answers(label, result.get("answers"), context)
        return output
    except Exception as error:  # noqa: BLE001 - the result carries the failure
        signal = options.get("signal")
        output["stopReason"] = (
            "aborted" if signal is not None and signal.aborted else "error"
        )
        output["errorMessage"] = format_provider_error(
            normalize_provider_error(error), f"{transport['label']} error"
        )
        return output

"""Checks for the System One classifier adapters and provider wrappers."""

import asyncio
import json
from typing import Any

import httpx
import pytest

from ai.api.classifier import (
    cloudflare_workers_ai as cloudflare_workers_ai_system_one,
)
from ai.api.classifier import (
    typesafe as typesafe_system_one,
)
from ai.providers.cloudflare_stream import (
    cloudflare_classifier,
    cloudflare_streams,
    resolve_cloudflare_model,
)
from ai.providers.opencode_headers import with_open_code_session_header

MODEL: Any = {
    "id": "system-one",
    "name": "System One",
    "api": "typesafe-system-one",
    "provider": "typesafe",
    "baseUrl": "https://api.typesafe.example/v1/",
    "input": ["text"],
    "cost": {"input": 1.0, "output": 2.0, "cacheRead": 0.0, "cacheWrite": 0.0},
    "contextWindow": 100000,
    "type": "classifier",
}

CONTEXT: Any = {
    "state": {"mood": "content", "score": 4},
    "questions": {
        "mood": {
            "type": "choice",
            "instructions": "Pick the mood.",
            "criteria": {"a": "Happy", "b": "Sad"},
        },
        "quality": {
            "type": "score",
            "instructions": "Rate it.",
            "criteria": ["bad", "good"],
        },
        "is_ok": {
            "type": "bool",
            "instructions": "Is it ok?",
            "criteria": {"true": "yes", "false": "no"},
        },
    },
}

ANSWERS = {
    "mood": {
        "type": "choice",
        "choice": "a",
        "probabilities": {"a": 0.9, "b": 0.1},
        "confidence": 0.9,
    },
    "quality": {"type": "score", "score": 1.0, "confidence": 0.8},
    "is_ok": {"type": "noul", "noul": 0.7},
}

USAGE = {"input_tokens": 10, "output_tokens": 5}


def _install_transport(monkeypatch: Any, handler: Any) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    transport = httpx.MockTransport(recording)
    originalClient = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return originalClient(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    return requests


def _run(create: Any) -> Any:
    async def run() -> Any:
        return await create()

    return asyncio.run(run())


def test_typesafe_classification_maps_bool_to_noul(
    monkeypatch: Any,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"answers": ANSWERS, "usage": USAGE})

    requests = _install_transport(monkeypatch, handler)
    result = _run(
        lambda: typesafe_system_one.classify(MODEL, CONTEXT, {"apiKey": "key-1"})
    )

    assert result["stopReason"] == "stop"
    assert result["answers"]["mood"] == ANSWERS["mood"]
    assert result["answers"]["quality"] == ANSWERS["quality"]
    assert result["answers"]["is_ok"] == {"type": "bool", "probability": 0.7}
    assert result["usage"]["input"] == 10
    assert result["usage"]["output"] == 5
    assert result["usage"]["totalTokens"] == 15
    assert result["usage"]["cost"]["total"] == pytest.approx(
        10 / 1_000_000 * 1.0 + 5 / 1_000_000 * 2.0
    )

    request = requests[0]
    assert str(request.url) == "https://api.typesafe.example/v1/systemone"
    assert request.headers["authorization"] == "Bearer key-1"
    body = json.loads(request.content)
    assert body["model"] == MODEL["id"]
    assert body["state"] == CONTEXT["state"]
    # Public bool questions travel as TypeSafe's wire-level `noul`.
    assert body["questions"]["is_ok"]["type"] == "noul"
    assert body["questions"]["mood"]["type"] == "choice"


def test_cloudflare_wraps_and_unwraps_run_records(
    monkeypatch: Any,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "state": "Completed",
                    "result": {"answers": ANSWERS, "usage": USAGE},
                },
            },
        )

    requests = _install_transport(monkeypatch, handler)
    model = {
        **MODEL,
        "api": "cloudflare-workers-ai-system-one",
        "provider": "cloudflare-workers-ai",
        "baseUrl": "https://api.cloudflare.com/client/v4/accounts/acct/ai",
    }
    result = _run(
        lambda: cloudflare_workers_ai_system_one.classify(
            model, CONTEXT, {"apiKey": "key-1"}
        )
    )

    assert result["stopReason"] == "stop"
    assert result["answers"]["is_ok"] == {"type": "bool", "probability": 0.7}
    request = requests[0]
    assert str(request.url) == (
        "https://api.cloudflare.com/client/v4/accounts/acct/ai/run"
    )
    body = json.loads(request.content)
    assert body["model"] == model["id"]
    assert body["input"]["questions"]["is_ok"]["type"] == "noul"


def test_cloudflare_direct_result_and_failure(
    monkeypatch: Any,
) -> None:
    responses = {
        "direct": httpx.Response(
            200,
            json={
                "success": True,
                "result": {"model": "clef", "answers": ANSWERS, "usage": USAGE},
            },
        ),
        "failed": httpx.Response(
            200,
            json={
                "success": False,
                "errors": [{"message": "boom"}, {"message": "bang"}],
            },
        ),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return (
            responses["failed"] if "fail" in str(request.url) else responses["direct"]
        )

    _install_transport(monkeypatch, handler)
    model = {
        **MODEL,
        "api": "cloudflare-workers-ai-system-one",
        "provider": "cloudflare-workers-ai",
        "baseUrl": "https://api.cloudflare.com/client/v4/accounts/acct/ai",
    }

    direct = _run(
        lambda: cloudflare_workers_ai_system_one.classify(
            model, CONTEXT, {"apiKey": "key-1"}
        )
    )
    assert direct["answers"]["mood"]["choice"] == "a"

    failed = _run(
        lambda: cloudflare_workers_ai_system_one.classify(
            {**model, "baseUrl": "https://api.cloudflare.com/fail"},
            CONTEXT,
            {"apiKey": "key-1"},
        )
    )
    assert failed["stopReason"] == "error"
    assert "Cloudflare Workers AI error: boom; bang" in failed["errorMessage"]


def test_malformed_answer_reports_an_error(monkeypatch: Any) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"answers": {"mood": {"type": "choice"}}})

    _install_transport(monkeypatch, handler)
    result = _run(
        lambda: typesafe_system_one.classify(MODEL, CONTEXT, {"apiKey": "key-1"})
    )

    assert result["stopReason"] == "error"
    assert result["errorMessage"].startswith("System One API")
    assert "did not return a choice answer" in result["errorMessage"]


def test_http_error_is_prefixed(monkeypatch: Any) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "nope"})

    _install_transport(monkeypatch, handler)
    result = _run(
        lambda: typesafe_system_one.classify(
            MODEL, CONTEXT, {"apiKey": "key-1", "maxRetries": 0}
        )
    )

    assert result["stopReason"] == "error"
    assert "System One API error" in result["errorMessage"]
    assert "400" in result["errorMessage"]


def test_unsupported_api_and_missing_key() -> None:
    wrong_api = _run(
        lambda: typesafe_system_one.classify(
            {**MODEL, "api": "other"}, CONTEXT, {"apiKey": "key-1"}
        )
    )
    assert "Unsupported classifier API: other" in wrong_api["errorMessage"]

    missing_key = _run(lambda: typesafe_system_one.classify(MODEL, CONTEXT, {}))
    assert "No API key for provider: typesafe" in missing_key["errorMessage"]


def test_cloudflare_placeholder_and_wrappers() -> None:
    model: Any = {
        "id": "m",
        "api": "openai-completions",
        "provider": "cloudflare-ai-gateway",
        "baseUrl": "https://gateway.example/v1/{CLOUDFLARE_ACCOUNT_ID}/{CLOUDFLARE_GATEWAY_ID}",
    }
    resolved = resolve_cloudflare_model(
        model,
        {"CLOUDFLARE_ACCOUNT_ID": "acct", "CLOUDFLARE_GATEWAY_ID": "gw"},
    )
    assert resolved["baseUrl"] == "https://gateway.example/v1/acct/gw"
    assert resolve_cloudflare_model(model, None) is model

    calls: list[Any] = []

    class Streams:
        def stream(self, model: Any, context: Any, options: Any = None) -> Any:
            calls.append(("stream", model, options))
            return "stream"

        def stream_simple(self, model: Any, context: Any, options: Any = None) -> Any:
            calls.append(("streamSimple", model, options))
            return "simple"

    wrapped = cloudflare_streams(Streams())
    assert (
        wrapped.stream(
            model,
            {},
            {"env": {"CLOUDFLARE_ACCOUNT_ID": "a", "CLOUDFLARE_GATEWAY_ID": "g"}},
        )
        == "stream"
    )
    assert calls[0][1]["baseUrl"] == "https://gateway.example/v1/a/g"

    class Classifier:
        async def classify(self, model: Any, context: Any, options: Any = None) -> Any:
            calls.append(("classify", model, options))
            return "result"

    assert (
        asyncio.run(
            cloudflare_classifier(Classifier()).classify(
                model, {}, {"env": {"CLOUDFLARE_ACCOUNT_ID": "a"}}
            )
        )
        == "result"
    )
    assert calls[-1][1]["baseUrl"].endswith("/a/{CLOUDFLARE_GATEWAY_ID}")


def test_opencode_session_header() -> None:
    seen: list[Any] = []

    class Streams:
        def stream(self, model: Any, context: Any, options: Any = None) -> Any:
            seen.append(options)
            return "stream"

        def stream_simple(self, model: Any, context: Any, options: Any = None) -> Any:
            seen.append(options)
            return "simple"

    wrapped = with_open_code_session_header(Streams())
    wrapped.stream({}, {}, {"sessionId": "sess-1"})
    assert seen[0]["headers"]["x-opencode-session"] == "sess-1"

    # An explicit header wins, and no session means no change.
    wrapped.stream(
        {}, {}, {"sessionId": "sess-1", "headers": {"X-OpenCode-Session": "custom"}}
    )
    assert seen[1]["headers"] == {"X-OpenCode-Session": "custom"}
    wrapped.stream({}, {}, None)
    assert seen[2] is None

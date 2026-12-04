"""End-to-end checks for the ``google-vertex`` adapter.

Requests go through ``httpx.MockTransport``: the Vertex SSE endpoint and, for the
ADC path, the OAuth token endpoint are scripted per test.
"""

import asyncio
import json
from functools import partial
from typing import Any

import httpx
import pytest

from ai.api.google import vertex as google_vertex
from ai.utils import google_auth
from ai.utils.abort import AbortController

MODEL: Any = {
    "id": "gemini-2.5-flash",
    "name": "Gemini 2.5 Flash",
    "api": "google-vertex",
    "provider": "google-vertex",
    "baseUrl": "https://{location}-aiplatform.googleapis.com",
    "reasoning": True,
    "input": ["text", "image"],
    "cost": {"input": 0.3, "output": 2.5, "cacheRead": 0.03, "cacheWrite": 0.0},
    "contextWindow": 1048576,
    "maxTokens": 65536,
    "type": "chat",
}

CONTEXT: Any = {
    "messages": [{"role": "user", "content": "hi", "timestamp": 1}],
}


def _sse(*chunks: dict[str, Any]) -> bytes:
    return "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks).encode()


def _install_transport(
    monkeypatch: pytest.MonkeyPatch, handler: Any
) -> list[httpx.Request]:
    """Route every ``httpx.AsyncClient`` in the test through one mock transport."""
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


async def _collect(stream: Any) -> list[dict[str, Any]]:
    return [event async for event in stream]


def _run(streamFactory: Any) -> list[dict[str, Any]]:
    """Run one stream; the adapter schedules its work on the running loop."""

    async def run() -> list[dict[str, Any]]:
        return await _collect(streamFactory())

    return asyncio.run(run())


def test_express_mode_streams_text_and_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "responseId": "resp-1",
                    "candidates": [{"content": {"parts": [{"text": "Hel"}]}}],
                },
                {
                    "candidates": [
                        {"content": {"parts": [{"text": "lo"}]}, "finishReason": "STOP"}
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 100,
                        "cachedContentTokenCount": 30,
                        "candidatesTokenCount": 10,
                        "thoughtsTokenCount": 5,
                        "totalTokenCount": 120,
                    },
                },
            ),
        )

    requests = _install_transport(monkeypatch, handler)
    events = _run(
        partial(google_vertex.stream, MODEL, CONTEXT, {"apiKey": " key-123 "})
    )

    assert [event["type"] for event in events] == [
        "start",
        "text_start",
        "text_delta",
        "text_delta",
        "text_end",
        "done",
    ]
    message = events[-1]["message"]
    assert message["responseId"] == "resp-1"
    assert message["content"] == [{"type": "text", "text": "Hello"}]
    assert message["stopReason"] == "stop"
    assert message["rawStopReason"] == "STOP"
    assert message["usage"]["input"] == 70
    assert message["usage"]["output"] == 15
    assert message["usage"]["cacheRead"] == 30
    assert message["usage"]["reasoning"] == 5
    assert message["usage"]["totalTokens"] == 120
    assert message["usage"]["cost"]["total"] == pytest.approx(
        70 / 1_000_000 * 0.3 + 15 / 1_000_000 * 2.5 + 30 / 1_000_000 * 0.03
    )

    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == (
        "https://aiplatform.googleapis.com/v1/publishers/google/models/"
        "gemini-2.5-flash:streamGenerateContent?alt=sse"
    )
    assert request.headers["x-goog-api-key"] == "key-123"
    assert json.loads(request.content) == {
        "contents": [{"role": "user", "parts": [{"text": "hi"}]}]
    }


def test_thinking_block_keeps_thought_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "thought": True,
                                        "text": "thin",
                                        "thoughtSignature": "sig-1",
                                    }
                                ]
                            }
                        }
                    ]
                },
                {
                    "candidates": [
                        {
                            "content": {"parts": [{"thought": True, "text": "king"}]},
                            "finishReason": "STOP",
                        }
                    ]
                },
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(
        partial(
            google_vertex.stream,
            MODEL,
            CONTEXT,
            {"apiKey": "k", "thinking": {"enabled": True, "budgetTokens": 2048}},
        )
    )

    assert [event["type"] for event in events] == [
        "start",
        "thinking_start",
        "thinking_delta",
        "thinking_delta",
        "thinking_end",
        "done",
    ]
    assert events[-1]["message"]["content"] == [
        {"type": "thinking", "thinking": "thinking", "thinkingSignature": "sig-1"}
    ]


def test_function_calls_get_unique_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": "Checking",
                                        "thoughtSignature": "text-sig",
                                    },
                                    {
                                        "functionCall": {
                                            "id": "dup",
                                            "name": "get_weather",
                                            "args": {"city": "SF"},
                                        },
                                        "thoughtSignature": "call-sig",
                                    },
                                ]
                            }
                        }
                    ]
                },
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "functionCall": {
                                            "id": "dup",
                                            "name": "get_weather",
                                            "args": {},
                                        }
                                    }
                                ]
                            },
                            "finishReason": "STOP",
                        }
                    ]
                },
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(google_vertex.stream, MODEL, CONTEXT, {"apiKey": "k"}))

    assert [event["type"] for event in events] == [
        "start",
        "text_start",
        "text_delta",
        "text_end",
        "toolcall_start",
        "toolcall_delta",
        "toolcall_end",
        "toolcall_start",
        "toolcall_delta",
        "toolcall_end",
        "done",
    ]
    message = events[-1]["message"]
    assert message["stopReason"] == "toolUse"
    assert message["content"][0] == {
        "type": "text",
        "text": "Checking",
        "textSignature": "text-sig",
    }
    tool_calls = [block for block in message["content"] if block["type"] == "toolCall"]
    assert [call["name"] for call in tool_calls] == ["get_weather", "get_weather"]
    assert tool_calls[0]["arguments"] == {"city": "SF"}
    assert tool_calls[0]["thoughtSignature"] == "call-sig"
    assert tool_calls[0]["id"] == "dup"
    assert tool_calls[1]["id"].startswith("get_weather_")
    assert json.loads(events[5]["delta"]) == {"city": "SF"}


def test_blocked_finish_reason_ends_in_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "candidates": [
                        {
                            "content": {"parts": [{"text": "nope"}]},
                            "finishReason": "SAFETY",
                        }
                    ]
                }
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(google_vertex.stream, MODEL, CONTEXT, {"apiKey": "k"}))

    assert events[-1]["type"] == "error"
    assert events[-1]["reason"] == "error"
    error = events[-1]["error"]
    assert error["stopReason"] == "error"
    assert "Provider stopped with: SAFETY" in error["errorMessage"]


def test_missing_finish_reason_ends_in_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=_sse({"candidates": [{"content": {"parts": [{"text": "x"}]}}]})
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(google_vertex.stream, MODEL, CONTEXT, {"apiKey": "k"}))

    assert events[-1]["type"] == "error"
    assert "without a finish reason" in events[-1]["error"]["errorMessage"]


def test_adc_mode_uses_project_location_and_caches_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    credentials_path = tmp_path / "adc.json"
    credentials_path.write_text(
        json.dumps(
            {
                "type": "authorized_user",
                "client_id": "client",
                "client_secret": "secret",
                "refresh_token": "refresh",
                "token_uri": "https://oauth2.example.com/token",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(google_auth, "_token_cache", {})

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.example.com":
            return httpx.Response(
                200, json={"access_token": "tok-1", "expires_in": 3600}
            )
        return httpx.Response(
            200,
            content=_sse(
                {
                    "candidates": [
                        {"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}
                    ]
                }
            ),
        )

    requests = _install_transport(monkeypatch, handler)
    options = {
        "env": {
            "GOOGLE_APPLICATION_CREDENTIALS": str(credentials_path),
            "GOOGLE_CLOUD_PROJECT": "proj",
            "GOOGLE_CLOUD_LOCATION": "us-central1",
        }
    }
    for _ in range(2):
        events = _run(partial(google_vertex.stream, MODEL, CONTEXT, options))
        assert events[-1]["type"] == "done"

    tokenRequests = [
        request for request in requests if request.url.host == "oauth2.example.com"
    ]
    assert len(tokenRequests) == 1
    assert tokenRequests[0].content.decode().split("&")[0] == "grant_type=refresh_token"

    vertexRequests = [
        request for request in requests if request.url.host != "oauth2.example.com"
    ]
    assert len(vertexRequests) == 2
    assert str(vertexRequests[0].url) == (
        "https://us-central1-aiplatform.googleapis.com/v1/projects/proj/locations/"
        "us-central1/publishers/google/models/"
        "gemini-2.5-flash:streamGenerateContent?alt=sse"
    )
    assert vertexRequests[0].headers["authorization"] == "Bearer tok-1"


def test_custom_base_url_is_the_collection_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "candidates": [
                        {"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}
                    ]
                }
            ),
        )

    requests = _install_transport(monkeypatch, handler)
    versioned = {**MODEL, "baseUrl": "https://proxy.example.com/v1beta"}
    _run(partial(google_vertex.stream, versioned, CONTEXT, {"apiKey": "k"}))
    plain = {**MODEL, "baseUrl": "https://proxy.example.com/"}
    _run(partial(google_vertex.stream, plain, CONTEXT, {"apiKey": "k"}))

    assert str(requests[0].url) == (
        "https://proxy.example.com/v1beta/publishers/google/models/"
        "gemini-2.5-flash:streamGenerateContent?alt=sse"
    )
    assert str(requests[1].url) == (
        "https://proxy.example.com/v1/publishers/google/models/"
        "gemini-2.5-flash:streamGenerateContent?alt=sse"
    )


def test_location_endpoints() -> None:
    assert google_vertex._resolve_endpoint(MODEL, "p", "global") == (
        "https://aiplatform.googleapis.com",
        "v1",
        "projects/p/locations/global",
    )
    assert google_vertex._resolve_endpoint(MODEL, "p", "us")[0] == (
        "https://aiplatform.us.rep.googleapis.com"
    )
    assert google_vertex._resolve_endpoint(MODEL, "p", "europe-west4")[0] == (
        "https://europe-west4-aiplatform.googleapis.com"
    )
    assert google_vertex._resolve_endpoint(MODEL, None, None) == (
        "https://aiplatform.googleapis.com",
        "v1",
        "",
    )


def test_stream_simple_maps_thinking(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_sse(
                {
                    "candidates": [
                        {"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}
                    ]
                }
            ),
        )

    _install_transport(monkeypatch, handler)
    pro: Any = {**MODEL, "id": "gemini-2.5-pro"}
    gemini3: Any = {**MODEL, "id": "gemini-3-pro-preview"}

    _run(
        partial(
            google_vertex.stream_simple,
            pro,
            CONTEXT,
            {"apiKey": "k", "reasoning": "high"},
        )
    )
    _run(
        partial(
            google_vertex.stream_simple,
            pro,
            CONTEXT,
            {
                "apiKey": "k",
                "reasoning": "medium",
                "thinkingBudgets": {"medium": 1234},
            },
        )
    )
    _run(
        partial(
            google_vertex.stream_simple,
            pro,
            CONTEXT,
            {"apiKey": "k", "reasoning": "off"},
        )
    )
    _run(
        partial(
            google_vertex.stream_simple,
            gemini3,
            CONTEXT,
            {"apiKey": "k", "reasoning": "high"},
        )
    )

    assert bodies[0]["generationConfig"]["thinkingConfig"] == {
        "includeThoughts": True,
        "thinkingBudget": 32768,
    }
    assert bodies[1]["generationConfig"]["thinkingConfig"] == {
        "includeThoughts": True,
        "thinkingBudget": 1234,
    }
    assert bodies[2]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}
    assert bodies[3]["generationConfig"]["thinkingConfig"] == {
        "includeThoughts": True,
        "thinkingLevel": "HIGH",
    }


def test_aborted_signal_ends_in_aborted(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_transport(monkeypatch, lambda _request: httpx.Response(200))
    controller = AbortController()
    controller.abort()

    events = _run(
        partial(
            google_vertex.stream,
            MODEL,
            CONTEXT,
            {"apiKey": "k", "signal": controller.signal},
        )
    )

    assert events[-1]["type"] == "error"
    assert events[-1]["reason"] == "aborted"
    assert events[-1]["error"]["stopReason"] == "aborted"


def test_retries_server_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = {"count": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(500, json={"error": {"message": "boom"}})
        return httpx.Response(
            200,
            content=_sse(
                {
                    "candidates": [
                        {"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}
                    ]
                }
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(
        partial(google_vertex.stream, MODEL, CONTEXT, {"apiKey": "k", "maxRetries": 1})
    )

    assert attempts["count"] == 2
    assert events[-1]["type"] == "done"


def test_project_and_location_are_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.delenv("GCLOUD_PROJECT", raising=False)
    with pytest.raises(RuntimeError, match="requires a project ID"):
        google_vertex.resolve_project({})
    monkeypatch.delenv("GOOGLE_CLOUD_LOCATION", raising=False)
    with pytest.raises(RuntimeError, match="requires a location"):
        google_vertex.resolve_location({})

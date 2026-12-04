"""Checks for the ``openai-codex-responses`` adapter."""

import asyncio
import base64
import json
import time
from functools import partial
from typing import Any

import httpx
import pytest

from ai.api.openai import codex_responses as codex

ACCOUNT_ID = "acct-1"


def _token(account_id: str = ACCOUNT_ID) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"RS256"}').rstrip(b"=").decode()
    payload = (
        base64.urlsafe_b64encode(
            json.dumps(
                {"https://api.openai.com/auth": {"chatgpt_account_id": account_id}}
            ).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    return f"{header}.{payload}.signature"


MODEL: Any = {
    "id": "gpt-5.1-codex",
    "name": "Codex",
    "api": "openai-codex-responses",
    "provider": "openai-codex",
    "baseUrl": "https://chatgpt.com/backend-api",
    "reasoning": True,
    "input": ["text", "image"],
    "cost": {"input": 1.0, "output": 2.0, "cacheRead": 0.1, "cacheWrite": 0.0},
    "contextWindow": 400000,
    "maxTokens": 128000,
    "compat": {"supportsMidConvoSystemMessages": True},
    "type": "chat",
}

CONTEXT: Any = {"messages": [{"role": "user", "content": "hi", "timestamp": 1}]}


def _sse(*events: dict[str, Any]) -> bytes:
    return "".join(f"data: {json.dumps(event)}\n\n" for event in events).encode()


SUCCESS_EVENTS = (
    {"type": "response.created", "response": {"id": "resp-1"}},
    {
        "type": "response.output_item.added",
        "output_index": 0,
        "item": {"type": "message", "id": "m1"},
    },
    {
        "type": "response.output_text.delta",
        "output_index": 0,
        "delta": "Hello",
    },
    {
        "type": "response.output_item.done",
        "output_index": 0,
        "item": {
            "type": "message",
            "id": "m1",
            "content": [{"type": "output_text", "text": "Hello"}],
        },
    },
    {
        "type": "response.completed",
        "response": {
            "id": "resp-1",
            "status": "completed",
            "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        },
    },
)


def _install_transport(
    monkeypatch: pytest.MonkeyPatch, handler: Any
) -> list[httpx.Request]:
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


def _run(factory: Any) -> Any:
    async def run() -> Any:
        return await _collect(factory())

    return asyncio.run(run())


def _decodeBody(request: httpx.Request) -> dict[str, Any]:
    content = request.content
    if request.headers.get("content-encoding") == "zstd":
        from compression import zstd

        content = zstd.decompress(content)
    return json.loads(content)


def test_streams_text_and_sends_codex_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: list[dict[str, Any]] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_sse(*SUCCESS_EVENTS))

    requests = _install_transport(monkeypatch, handler)
    events = _run(
        partial(
            codex.stream,
            MODEL,
            CONTEXT,
            {
                "apiKey": _token(),
                "sessionId": "sess-1",
                "onResponse": lambda response, _model: observed.append(response),
            },
        )
    )

    assert [event["type"] for event in events] == [
        "start",
        "text_start",
        "text_delta",
        "text_end",
        "done",
    ]
    message = events[-1]["message"]
    assert message["content"][0]["text"] == "Hello"
    assert message["stopReason"] == "stop"
    assert message["usage"]["input"] == 10
    assert message["usage"]["output"] == 5
    assert observed[0]["status"] == 200

    request = requests[0]
    assert str(request.url) == "https://chatgpt.com/backend-api/codex/responses"
    assert request.headers["authorization"] == f"Bearer {_token()}"
    assert request.headers["chatgpt-account-id"] == ACCOUNT_ID
    assert request.headers["originator"] == "seed"
    assert request.headers["OpenAI-Beta"] == "responses=experimental"
    assert request.headers["accept"] == "text/event-stream"
    assert request.headers["session-id"] == "sess-1"
    assert request.headers["x-client-request-id"] == "sess-1"

    body = _decodeBody(request)
    assert body["model"] == MODEL["id"]
    assert body["store"] is False
    assert body["stream"] is True
    assert body["instructions"] == "You are a helpful assistant."
    assert body["text"] == {"verbosity": "low"}
    assert body["include"] == ["reasoning.encrypted_content"]
    assert body["tool_choice"] == "auto"
    assert body["parallel_tool_calls"] is True
    assert body["prompt_cache_key"] == "sess-1"
    assert body["input"] == [
        {"role": "user", "content": [{"type": "input_text", "text": "hi"}]}
    ]


def test_error_event_becomes_codex_api_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {"type": "response.created", "response": {"id": "r"}},
                {"type": "error", "code": "bad_thing", "message": "it broke"},
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(codex.stream, MODEL, CONTEXT, {"apiKey": _token()}))

    assert events[-1]["type"] == "error"
    assert events[-1]["error"]["stopReason"] == "error"
    assert "Codex error: it broke" in events[-1]["error"]["errorMessage"]


def test_failed_response_reports_message(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {"type": "response.created", "response": {"id": "r"}},
                {
                    "type": "response.failed",
                    "response": {"error": {"code": "oops", "message": "failed hard"}},
                },
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(codex.stream, MODEL, CONTEXT, {"apiKey": _token()}))

    assert events[-1]["type"] == "error"
    assert "failed hard" in events[-1]["error"]["errorMessage"]


def test_usage_limit_error_is_friendly(monkeypatch: pytest.MonkeyPatch) -> None:
    resets_at = time.time() + 5 * 60

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={
                "error": {
                    "code": "usage_limit_reached",
                    "message": "limit",
                    "plan_type": "PLUS",
                    "resets_at": resets_at,
                }
            },
        )

    _install_transport(monkeypatch, handler)
    events = _run(
        partial(codex.stream, MODEL, CONTEXT, {"apiKey": _token(), "maxRetries": 0})
    )

    assert events[-1]["type"] == "error"
    assert events[-1]["error"]["errorMessage"].startswith(
        "You have hit your ChatGPT usage limit (plus plan)."
    )
    assert "min." in events[-1]["error"]["errorMessage"]


def test_retryable_status_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = {"count": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(
                500, headers={"retry-after-ms": "1"}, json={"error": "boom"}
            )
        return httpx.Response(200, content=_sse(*SUCCESS_EVENTS))

    _install_transport(monkeypatch, handler)
    events = _run(
        partial(codex.stream, MODEL, CONTEXT, {"apiKey": _token(), "maxRetries": 1})
    )

    assert attempts["count"] == 2
    assert events[-1]["type"] == "done"


def test_account_id_extraction() -> None:
    assert codex.extract_account_id(_token()) == ACCOUNT_ID
    with pytest.raises(RuntimeError, match="Failed to extract accountId"):
        codex.extract_account_id("not-a-jwt")
    with pytest.raises(RuntimeError, match="Failed to extract accountId"):
        codex.extract_account_id(_token(""))


def test_url_and_tier_helpers() -> None:
    assert (
        codex.resolve_codex_url("https://example.com")
        == "https://example.com/codex/responses"
    )
    assert (
        codex.resolve_codex_url("https://example.com/codex")
        == "https://example.com/codex/responses"
    )
    assert (
        codex.resolve_codex_url("https://example.com/codex/responses")
        == "https://example.com/codex/responses"
    )
    assert (
        codex.resolve_codex_web_socket_url("https://example.com")
        == "wss://example.com/codex/responses"
    )

    usage: Any = {
        "input": 1,
        "output": 1,
        "cacheRead": 1,
        "cacheWrite": 1,
        "totalTokens": 4,
        "cost": {
            "input": 1.0,
            "output": 2.0,
            "cacheRead": 0.5,
            "cacheWrite": 0.25,
            "total": 3.75,
        },
    }
    codex.apply_service_tier_pricing(usage, "flex", MODEL)
    assert usage["cost"]["total"] == pytest.approx(1.875)
    assert codex.get_service_tier_cost_multiplier({"id": "gpt-5.5"}, "priority") == 2.5
    assert codex.get_service_tier_cost_multiplier(MODEL, "priority") == 2.0
    assert codex.get_service_tier_cost_multiplier(MODEL, None) == 1.0


def test_request_body_reasoning_and_cache_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_sse(*SUCCESS_EVENTS))

    requests = _install_transport(monkeypatch, handler)
    _run(
        partial(
            codex.stream,
            MODEL,
            CONTEXT,
            {
                "apiKey": _token(),
                "cacheRetention": "none",
                "reasoningEffort": "high",
                "reasoningSummary": "concise",
                "serviceTier": "flex",
                "textVerbosity": "high",
                "toolChoice": "required",
                "temperature": 0.3,
            },
        )
    )

    body = _decodeBody(requests[0])
    assert "prompt_cache_key" not in body
    assert body["reasoning"] == {"effort": "high", "summary": "concise"}
    assert body["service_tier"] == "flex"
    assert body["text"] == {"verbosity": "high"}
    assert body["tool_choice"] == "required"
    assert body["temperature"] == 0.3


def test_websocket_debug_api_is_inert() -> None:
    assert codex.get_open_ai_codex_web_socket_debug_stats("s") is None
    assert codex.reset_open_ai_codex_web_socket_debug_stats() is None
    assert codex.close_open_ai_codex_web_socket_sessions() is None

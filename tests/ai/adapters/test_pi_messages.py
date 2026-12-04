"""End-to-end checks for the ``pi-messages`` adapter."""

import asyncio
import json
from functools import partial
from typing import Any

import httpx
import pytest

from ai.api.pi import messages as pi_messages

MODEL: Any = {
    "id": "pi-large",
    "name": "Seed Large",
    "api": "pi-messages",
    "provider": "radius",
    "baseUrl": "https://api.example.com/v1/",
    "reasoning": True,
    "input": ["text", "image"],
    "cost": {"input": 1.0, "output": 2.0, "cacheRead": 0.1, "cacheWrite": 0.0},
    "contextWindow": 128000,
    "maxTokens": 8192,
    "type": "chat",
}

CONTEXT: Any = {"messages": [{"role": "user", "content": "hi", "timestamp": 1}]}

USAGE: dict[str, Any] = {
    "input": 10,
    "output": 5,
    "cacheRead": 2,
    "cacheWrite": 0,
    "totalTokens": 15,
    "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0},
}


def _sse(*events: dict[str, Any]) -> bytes:
    return b"".join(f"data: {json.dumps(event)}\n\n".encode() for event in events)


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


def _run(streamFactory: Any) -> list[dict[str, Any]]:
    async def run() -> list[dict[str, Any]]:
        return await _collect(streamFactory())

    return asyncio.run(run())


def test_streams_events_and_sends_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {"type": "start"},
                {"type": "text_start", "contentIndex": 0},
                {"type": "text_delta", "contentIndex": 0, "delta": "Hel"},
                {"type": "text_delta", "contentIndex": 0, "delta": "lo"},
                {
                    "type": "text_end",
                    "contentIndex": 0,
                    "content": "Hello",
                    "contentSignature": "sig-1",
                },
                {
                    "type": "done",
                    "reason": "stop",
                    "usage": USAGE,
                    "responseId": "resp-1",
                },
            ),
        )

    requests = _install_transport(monkeypatch, handler)
    seen: list[dict[str, Any]] = []
    events = _run(
        partial(
            pi_messages.stream,
            MODEL,
            CONTEXT,
            {
                "apiKey": "key-1",
                "debug": True,
                "maxTokens": 256,
                "sessionId": "sess-1",
                "onProviderStreamEvent": lambda event, _model: seen.append(event),
            },
        )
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
    assert message["content"] == [
        {"type": "text", "text": "Hello", "textSignature": "sig-1"}
    ]
    assert message["stopReason"] == "stop"
    assert message["responseId"] == "resp-1"
    assert message["usage"] == USAGE
    assert [event["type"] for event in seen] == [
        "start",
        "text_start",
        "text_delta",
        "text_delta",
        "text_end",
        "done",
    ]

    request = requests[0]
    assert str(request.url) == "https://api.example.com/v1/messages?debug=1"
    assert request.headers["authorization"] == "Bearer key-1"
    body = json.loads(request.content)
    assert body["model"] == MODEL["id"]
    assert body["context"] == CONTEXT
    assert body["options"]["maxTokens"] == 256
    assert body["options"]["sessionId"] == "sess-1"


def test_thinking_and_redacted_events(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {"type": "thinking_start", "contentIndex": 0},
                {"type": "thinking_delta", "contentIndex": 0, "delta": "hmm"},
                {
                    "type": "thinking_end",
                    "contentIndex": 0,
                    "content": "hmm",
                    "contentSignature": "encrypted",
                    "redacted": True,
                },
                {"type": "done", "reason": "stop", "usage": USAGE},
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(pi_messages.stream, MODEL, CONTEXT, {"apiKey": "key-1"}))

    assert events[-1]["message"]["content"] == [
        {
            "type": "thinking",
            "thinking": "hmm",
            "thinkingSignature": "encrypted",
            "redacted": True,
        }
    ]


def test_tool_call_events(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "type": "toolcall_start",
                    "contentIndex": 0,
                    "id": "call-1",
                    "toolName": "get_weather",
                },
                {"type": "toolcall_delta", "contentIndex": 0, "delta": '{"city"'},
                {"type": "toolcall_delta", "contentIndex": 0, "delta": ': "SF"}'},
                {
                    "type": "toolcall_end",
                    "contentIndex": 0,
                    "toolCall": {
                        "type": "toolCall",
                        "id": "call-1",
                        "name": "get_weather",
                        "arguments": {"city": "SF"},
                    },
                },
                {"type": "done", "reason": "toolUse", "usage": USAGE},
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(pi_messages.stream, MODEL, CONTEXT, {"apiKey": "key-1"}))

    assert [event["type"] for event in events] == [
        "toolcall_start",
        "toolcall_delta",
        "toolcall_delta",
        "toolcall_end",
        "done",
    ]
    assert events[-1]["message"]["content"] == [
        {
            "type": "toolCall",
            "id": "call-1",
            "name": "get_weather",
            "arguments": {"city": "SF"},
        }
    ]


def test_rewrite_is_recorded_as_diagnostic(monkeypatch: pytest.MonkeyPatch) -> None:
    rewrite = {
        "policyId": "policy-1",
        "policyVersion": 2,
        "changed": True,
        "tokenCountChange": -4,
        "messageCountChange": 0,
        "systemPromptChanged": False,
    }

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {"type": "done", "reason": "stop", "usage": USAGE, "rewrite": rewrite}
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(pi_messages.stream, MODEL, CONTEXT, {"apiKey": "key-1"}))

    diagnostics = events[-1]["message"]["diagnostics"]
    assert diagnostics[0]["type"] == "pi_messages_rewrite"
    assert diagnostics[0]["details"] == rewrite


def test_http_error_becomes_response_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": {"message": "bad request", "code": "invalid_request"}},
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(pi_messages.stream, MODEL, CONTEXT, {"apiKey": "key-1"}))

    assert events[-1]["type"] == "error"
    error = events[-1]["error"]
    assert error["errorMessage"] == "400 Bad Request: bad request (invalid_request)"
    diagnostic = error["diagnostics"][0]
    assert diagnostic["type"] == "pi_messages_response_failure"
    assert diagnostic["details"]["status"] == 400
    assert diagnostic["details"]["error"] == {
        "message": "bad request",
        "code": "invalid_request",
    }


def test_stream_without_terminal_event_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=_sse({"type": "text_start", "contentIndex": 0})
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(pi_messages.stream, MODEL, CONTEXT, {"apiKey": "key-1"}))

    assert events[-1]["type"] == "error"
    assert "without a terminal event" in events[-1]["error"]["errorMessage"]


def test_stream_simple_forwards_reasoning(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_sse({"type": "done", "reason": "stop", "usage": USAGE}),
        )

    _install_transport(monkeypatch, handler)
    _run(
        partial(
            pi_messages.stream_simple,
            MODEL,
            CONTEXT,
            {"apiKey": "key-1", "reasoning": "high", "toolChoice": "auto"},
        )
    )

    assert bodies[0]["options"]["reasoning"] == "high"
    assert bodies[0]["options"]["toolChoice"] == "auto"

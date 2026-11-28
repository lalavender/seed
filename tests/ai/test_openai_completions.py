"""Checks for the ``openai-completions`` adapter's stream-error handling."""

import asyncio
import json
from functools import partial
from typing import Any

import httpx
import pytest

from ai.api import openai_completions
from ai.utils.retry import is_retryable_assistant_error

MODEL: Any = {
    "id": "deepseek-v4.1-flash-eco",
    "name": "DeepSeek V4.1 Flash Eco",
    "api": "openai-completions",
    "provider": "magpie",
    "baseUrl": "http://127.0.0.1:3425/v1",
    "reasoning": True,
    "input": ["text"],
    "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
    "contextWindow": 8192,
    "maxTokens": 1024,
}

CONTEXT: Any = {"messages": [{"role": "user", "content": "hi", "timestamp": 1}]}


def _sse(*chunks: dict[str, Any]) -> bytes:
    return "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks).encode()


def _install_transport(
    monkeypatch: pytest.MonkeyPatch, handler: Any
) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    transport = httpx.MockTransport(recording)
    original_client = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return original_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    return requests


async def _collect(stream: Any) -> list[dict[str, Any]]:
    return [event async for event in stream]


def _run(factory: Any) -> list[dict[str, Any]]:
    async def run() -> list[dict[str, Any]]:
        return await _collect(factory())

    return asyncio.run(run())


def test_error_chunk_surfaces_provider_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A gateway error-only chunk keeps its message and stays retryable."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "id": "cmpl-1",
                    "choices": [
                        {"delta": {"content": "partial"}, "finish_reason": None}
                    ],
                },
                {
                    "error": {
                        "message": "Open Design: connection lost mid-reply",
                        "type": "api_error",
                    }
                },
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(openai_completions.stream, MODEL, CONTEXT, {"apiKey": "key"}))

    assert [event["type"] for event in events] == [
        "start",
        "text_start",
        "text_delta",
        "error",
    ]
    error_message = events[-1]["error"]["errorMessage"]
    assert error_message == "Open Design: connection lost mid-reply"
    assert is_retryable_assistant_error(events[-1]["error"])


def test_error_chunk_without_message_keeps_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An error object without a message keeps the raw payload for diagnosis."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse({"error": {"code": "server_error"}}),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(openai_completions.stream, MODEL, CONTEXT, {"apiKey": "key"}))

    assert [event["type"] for event in events] == ["start", "error"]
    assert events[-1]["error"]["errorMessage"] == '{"code":"server_error"}'


def test_type_error_chunk_surfaces_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An Anthropic-style ``type: error`` chunk is handled as well."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse({"type": "error", "message": "upstream reset"}),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(openai_completions.stream, MODEL, CONTEXT, {"apiKey": "key"}))

    assert [event["type"] for event in events] == ["start", "error"]
    assert events[-1]["error"]["errorMessage"] == "upstream reset"


def test_stream_without_finish_reason_still_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stream that closes without a finish_reason and without an error stays loud."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "id": "cmpl-1",
                    "choices": [
                        {"delta": {"content": "partial"}, "finish_reason": None}
                    ],
                }
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(openai_completions.stream, MODEL, CONTEXT, {"apiKey": "key"}))

    assert [event["type"] for event in events] == [
        "start",
        "text_start",
        "text_delta",
        "text_end",
        "error",
    ]
    assert events[-1]["error"]["errorMessage"] == "Stream ended without finish_reason"

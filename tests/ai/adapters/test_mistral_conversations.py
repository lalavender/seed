"""End-to-end checks for the ``mistral-conversations`` adapter."""

import asyncio
import json
from functools import partial
from typing import Any

import httpx
import pytest

from ai.api.mistral import conversations as mistral

MODEL: Any = {
    "id": "mistral-large-latest",
    "name": "Mistral Large",
    "api": "mistral-conversations",
    "provider": "mistral",
    "baseUrl": "https://api.mistral.ai",
    "reasoning": True,
    "input": ["text", "image"],
    "cost": {"input": 2.0, "output": 6.0, "cacheRead": 0.2, "cacheWrite": 0.0},
    "contextWindow": 128000,
    "maxTokens": 8192,
    "type": "chat",
}

CONTEXT: Any = {"messages": [{"role": "user", "content": "hi", "timestamp": 1}]}


def _sse(*chunks: dict[str, Any]) -> bytes:
    return "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks).encode() + (
        b"data: [DONE]\n\n"
    )


def _chunk(
    *,
    content: Any = None,
    tool_calls: list[dict[str, Any]] | None = None,
    finish_reason: str | None = None,
    usage: dict[str, Any] | None = None,
    chunkId: str | None = "cmpl-1",
) -> dict[str, Any]:
    delta: dict[str, Any] = {}
    if content is not None:
        delta["content"] = content
    if tool_calls is not None:
        delta["tool_calls"] = tool_calls
    data: dict[str, Any] = {
        "id": chunkId,
        "choices": [{"finish_reason": finish_reason, "delta": delta}],
    }
    if usage is not None:
        data["usage"] = usage
    return data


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


def test_streams_text_usage_and_wire_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                _chunk(content="Hel"),
                _chunk(content=["lo"]),
                _chunk(finish_reason="stop"),
                _chunk(
                    finish_reason=None,
                    usage={
                        "prompt_tokens": 100,
                        "prompt_tokens_details": {"cached_tokens": 30},
                        "completion_tokens": 10,
                        "total_tokens": 110,
                    },
                ),
            ),
        )

    requests = _install_transport(monkeypatch, handler)
    events = _run(
        partial(
            mistral.stream,
            MODEL,
            CONTEXT,
            {"apiKey": "key-1", "sessionId": "sess-1", "maxTokens": 100},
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
    assert message["responseId"] == "cmpl-1"
    assert message["content"] == [{"type": "text", "text": "Hello"}]
    assert message["stopReason"] == "stop"
    usage = message["usage"]
    assert usage["input"] == 70
    assert usage["output"] == 10
    assert usage["cacheRead"] == 30
    assert usage["totalTokens"] == 110
    assert usage["cost"]["total"] == pytest.approx(
        70 / 1_000_000 * 2.0 + 10 / 1_000_000 * 6.0 + 30 / 1_000_000 * 0.2
    )

    request = requests[0]
    assert str(request.url) == "https://api.mistral.ai/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer key-1"
    assert request.headers["x-affinity"] == "sess-1"
    body = json.loads(request.content)
    assert body["model"] == MODEL["id"]
    assert body["stream"] is True
    assert body["max_tokens"] == 100
    assert body["prompt_cache_key"] == "sess-1"
    assert body["messages"] == [{"role": "user", "content": "hi"}]


def test_thinking_chunks_open_a_thinking_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                _chunk(content=[{"type": "thinking", "thinking": [{"text": "hmm"}]}]),
                _chunk(content=[{"type": "text", "text": "answer"}]),
                _chunk(finish_reason="stop"),
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(mistral.stream, MODEL, CONTEXT, {"apiKey": "key-1"}))

    assert [event["type"] for event in events] == [
        "start",
        "thinking_start",
        "thinking_delta",
        "thinking_end",
        "text_start",
        "text_delta",
        "text_end",
        "done",
    ]
    assert events[-1]["message"]["content"] == [
        {"type": "thinking", "thinking": "hmm"},
        {"type": "text", "text": "answer"},
    ]


def test_tool_calls_continue_by_index(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                _chunk(
                    tool_calls=[
                        {
                            "index": 0,
                            "id": None,
                            "function": {"name": "get_weather", "arguments": '{"city"'},
                        }
                    ]
                ),
                _chunk(
                    tool_calls=[
                        {
                            "index": 0,
                            "function": {"name": "get_weather", "arguments": ': "SF"}'},
                        }
                    ]
                ),
                _chunk(finish_reason="tool_calls"),
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(mistral.stream, MODEL, CONTEXT, {"apiKey": "key-1"}))

    assert [event["type"] for event in events] == [
        "start",
        "toolcall_start",
        "toolcall_delta",
        "toolcall_delta",
        "toolcall_end",
        "done",
    ]
    message = events[-1]["message"]
    assert message["stopReason"] == "toolUse"
    tool_call = message["content"][0]
    assert tool_call["type"] == "toolCall"
    assert tool_call["name"] == "get_weather"
    assert tool_call["arguments"] == {"city": "SF"}
    assert len(tool_call["id"]) == mistral.MISTRAL_TOOL_CALL_ID_LENGTH
    assert "partialArgs" not in tool_call


def test_unknown_finish_reason_reports_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(_chunk(content="x"), _chunk(finish_reason="content_filter")),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(mistral.stream, MODEL, CONTEXT, {"apiKey": "key-1"}))

    assert events[-1]["type"] == "error"
    assert events[-1]["error"]["errorMessage"] == (
        "Provider stopped with: content_filter"
    )


def test_http_error_reports_status_and_calls_on_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"message": "bad request"})

    observed: list[dict[str, Any]] = []
    _install_transport(monkeypatch, handler)
    events = _run(
        partial(
            mistral.stream,
            MODEL,
            CONTEXT,
            {
                "apiKey": "key-1",
                "onResponse": lambda response, _model: observed.append(response),
            },
        )
    )

    assert observed[-1]["status"] == 400
    assert events[-1]["type"] == "error"
    assert events[-1]["error"]["errorMessage"].startswith("Mistral API error (400): ")


def test_stream_simple_maps_reasoning(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_sse(_chunk(content="x"), _chunk(finish_reason="stop")),
        )

    _install_transport(monkeypatch, handler)

    _run(
        partial(
            mistral.stream_simple,
            MODEL,
            CONTEXT,
            {"apiKey": "key-1", "reasoning": "medium"},
        )
    )
    assert bodies[0]["prompt_mode"] == "reasoning"

    mappedModel: Any = {**MODEL, "thinkingLevelMap": {"medium": "medium"}}
    _run(
        partial(
            mistral.stream_simple,
            mappedModel,
            CONTEXT,
            {"apiKey": "key-1", "reasoning": "medium"},
        )
    )
    assert bodies[1]["reasoning_effort"] == "medium"
    assert "prompt_mode" not in bodies[1]

    _run(
        partial(
            mistral.stream_simple,
            MODEL,
            CONTEXT,
            {"apiKey": "key-1", "reasoning": "off"},
        )
    )
    assert "prompt_mode" not in bodies[2]
    assert "reasoning_effort" not in bodies[2]


def test_tool_result_text_and_image_omission(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_sse(_chunk(content="x"), _chunk(finish_reason="stop")),
        )

    _install_transport(monkeypatch, handler)
    context: Any = {
        "messages": [
            {"role": "user", "content": "go", "timestamp": 1},
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "toolCall",
                        "id": "call-1",
                        "name": "look",
                        "arguments": {},
                    }
                ],
                "api": "mistral-conversations",
                "provider": "mistral",
                "model": MODEL["id"],
                "usage": {
                    "input": 0,
                    "output": 0,
                    "cacheRead": 0,
                    "cacheWrite": 0,
                    "totalTokens": 0,
                    "cost": {
                        "input": 0,
                        "output": 0,
                        "cacheRead": 0,
                        "cacheWrite": 0,
                        "total": 0,
                    },
                },
                "stopReason": "toolUse",
                "timestamp": 2,
            },
            {
                "role": "toolResult",
                "toolCallId": "call-1",
                "toolName": "look",
                "content": [
                    {"type": "image", "mimeType": "image/png", "data": "aGVsbG8="},
                    {"type": "text", "text": "hi there"},
                ],
                "isError": True,
                "timestamp": 3,
            },
        ]
    }
    textOnly: Any = {**MODEL, "input": ["text"]}

    _run(partial(mistral.stream, textOnly, context, {"apiKey": "key-1"}))

    toolMessage = bodies[0]["messages"][-1]
    assert toolMessage["role"] == "tool"
    assert toolMessage["tool_call_id"] == "call-1"
    # transformMessages already downgraded the unsupported image to a placeholder.
    assert toolMessage["content"] == [
        {
            "type": "text",
            "text": "[tool error] (tool image omitted: model does not support images)\nhi there",
        }
    ]

    # A vision model receives the image as a data URL after the text.
    bodies.clear()
    _run(partial(mistral.stream, MODEL, context, {"apiKey": "key-1"}))
    visionToolMessage = bodies[0]["messages"][-1]
    assert visionToolMessage["content"] == [
        {"type": "text", "text": "[tool error] hi there"},
        {"type": "image_url", "image_url": "data:image/png;base64,aGVsbG8="},
    ]


def test_user_images_become_data_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_sse(_chunk(content="x"), _chunk(finish_reason="stop")),
        )

    _install_transport(monkeypatch, handler)
    context: Any = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "look"},
                    {"type": "image", "mimeType": "image/jpeg", "data": "aGVsbG8="},
                ],
                "timestamp": 1,
            }
        ]
    }

    _run(partial(mistral.stream, MODEL, context, {"apiKey": "key-1"}))

    assert bodies[0]["messages"] == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "look"},
                {"type": "image_url", "image_url": "data:image/jpeg;base64,aGVsbG8="},
            ],
        }
    ]


def test_tool_call_ids_are_unique_and_short() -> None:
    normalize = mistral.create_mistral_tool_call_id_normalizer()

    first = normalize("call-1")
    second = normalize("call-2")
    same = normalize("call-1")

    assert same == first
    assert first != second
    assert len(first) == len(second) == mistral.MISTRAL_TOOL_CALL_ID_LENGTH
    assert len(normalize("abcdefghi")) == mistral.MISTRAL_TOOL_CALL_ID_LENGTH

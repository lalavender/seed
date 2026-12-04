"""Checks for the shared HTTP/SSE transport."""

import asyncio

import httpx
import pytest

from ai.api.transport import HttpStatusError, stream_sse


def _collect(url: str, transport: httpx.AsyncBaseTransport) -> list[object]:
    async def run() -> list[object]:
        return [
            event
            async for event in stream_sse(
                "POST", url, json_body={}, transport=transport
            )
        ]

    return asyncio.run(run())


def test_sse_frames_join_data_lines_and_keep_last_event_id() -> None:
    body = (
        b": keep-alive\n"
        b"event: message\n"
        b"id: 1\n"
        b'data: {"a": 1}\n'
        b'data: {"b": 2}\n\n'
        b"data: [DONE]\n\n"
    )
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, content=body))

    events = _collect("https://example.test/stream", transport)

    assert len(events) == 2
    assert events[0].event == "message"
    assert events[0].data == '{"a": 1}\n{"b": 2}'
    assert events[0].id == "1"
    assert events[1].data == "[DONE]"
    assert events[1].id == "1"


def test_error_body_is_capped() -> None:
    body = b"x" * (128 * 1024)
    transport = httpx.MockTransport(lambda _request: httpx.Response(400, content=body))

    with pytest.raises(HttpStatusError) as caught:
        _collect("https://example.test/stream", transport)

    assert caught.value.status == 400
    assert len(caught.value.body) == 64 * 1024

"""End-to-end checks for the ``bedrock-converse-stream`` adapter.

Requests go through ``httpx.MockTransport``; the response body is built with the
AWS event-stream framing, so the adapter's decoder is exercised for real.
"""

import asyncio
import base64
import json
import zlib
from functools import partial
from typing import Any

import httpx
import pytest

from ai.api import bedrock_converse_stream as bedrock
from ai.utils import aws_credentials

MODEL: Any = {
    "id": "anthropic.claude-sonnet-4-20250514-v1:0",
    "name": "Claude Sonnet 4",
    "api": "bedrock-converse-stream",
    "provider": "amazon-bedrock",
    "baseUrl": "https://bedrock-runtime.us-east-1.amazonaws.com",
    "reasoning": True,
    "input": ["text", "image"],
    "cost": {"input": 3.0, "output": 15.0, "cacheRead": 0.3, "cacheWrite": 3.75},
    "contextWindow": 200000,
    "maxTokens": 64000,
    "type": "chat",
}

CONTEXT: Any = {"messages": [{"role": "user", "content": "hi", "timestamp": 1}]}
ENV = {"AWS_ACCESS_KEY_ID": "AKIDEXAMPLE", "AWS_SECRET_ACCESS_KEY": "secret"}
TOOL: Any = {
    "name": "get_weather",
    "description": "Weather lookup",
    "parameters": {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
    },
}


def _frame(payload: dict[str, Any]) -> bytes:
    """Encode one event-stream message the way Bedrock does."""
    headers = b""
    for name, value in {
        ":event-type": next(iter(payload)),
        ":message-type": "event",
    }.items():
        encodedName = name.encode()
        encodedValue = value.encode()
        headers += bytes([len(encodedName)]) + encodedName
        headers += b"\x07" + len(encodedValue).to_bytes(2, "big") + encodedValue

    payload_bytes = json.dumps(payload).encode()
    total_length = 12 + len(headers) + len(payload_bytes) + 4
    prelude = total_length.to_bytes(4, "big") + len(headers).to_bytes(4, "big")
    prelude += zlib.crc32(prelude).to_bytes(4, "big")
    message = prelude + headers + payload_bytes
    return message + zlib.crc32(message).to_bytes(4, "big")


def _eventStream(*payloads: dict[str, Any]) -> bytes:
    return b"".join(_frame(payload) for payload in payloads)


TEXT_EVENTS = (
    {"messageStart": {"role": "assistant"}},
    {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "Hel"}}},
    {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "lo"}}},
    {"contentBlockStop": {"contentBlockIndex": 0}},
    {"messageStop": {"stopReason": "end_turn"}},
    {
        "metadata": {
            "usage": {
                "inputTokens": 100,
                "outputTokens": 10,
                "cacheReadInputTokens": 20,
                "cacheWriteInputTokens": 5,
                "cacheDetails": [{"ttl": "1h", "inputTokens": 5}, {"ttl": "5m"}],
                "totalTokens": 110,
            }
        }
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
    monkeypatch.setattr(aws_credentials, "_cache", {})
    return requests


async def _collect(stream: Any) -> list[dict[str, Any]]:
    return [event async for event in stream]


def _run(streamFactory: Any) -> list[dict[str, Any]]:
    async def run() -> list[dict[str, Any]]:
        return await _collect(streamFactory())

    return asyncio.run(run())


def _assertSigned(request: httpx.Request) -> None:
    assert request.headers["x-amz-date"]
    assert request.headers["x-amz-content-sha256"]
    authorization = request.headers["authorization"]
    assert authorization.startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
    assert "/us-east-1/bedrock/aws4_request" in authorization
    assert "SignedHeaders=" in authorization


def test_streams_text_usage_and_sigv4(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_eventStream(*TEXT_EVENTS))

    requests = _install_transport(monkeypatch, handler)
    events = _run(partial(bedrock.stream, MODEL, CONTEXT, {"env": ENV}))

    assert [event["type"] for event in events] == [
        "start",
        "text_start",
        "text_delta",
        "text_delta",
        "text_end",
        "done",
    ]
    message = events[-1]["message"]
    assert message["content"] == [{"type": "text", "text": "Hello"}]
    assert message["stopReason"] == "stop"
    assert message["rawStopReason"] == "end_turn"
    usage = message["usage"]
    assert usage["input"] == 100
    assert usage["output"] == 10
    assert usage["cacheRead"] == 20
    assert usage["cacheWrite"] == 5
    assert usage["cacheWrite1h"] == 5
    assert usage["totalTokens"] == 110
    # A 1h cache write is charged at 2x the input rate, not the cache-write rate.
    assert usage["cost"]["total"] == pytest.approx(
        100 / 1_000_000 * 3.0
        + 10 / 1_000_000 * 15.0
        + 20 / 1_000_000 * 0.3
        + 5 / 1_000_000 * 3.0 * 2
    )

    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == (
        "https://bedrock-runtime.us-east-1.amazonaws.com/model/"
        "anthropic.claude-sonnet-4-20250514-v1%3A0/converse-stream"
    )
    _assertSigned(request)
    body = json.loads(request.content)
    assert body["modelId"] == MODEL["id"]
    assert body["messages"] == [
        {
            "role": "user",
            "content": [{"text": "hi"}, {"cachePoint": {"type": "default"}}],
        }
    ]
    # Claude models cap the output at the model's maxTokens when the caller sets none.
    assert body["inferenceConfig"] == {"maxTokens": MODEL["maxTokens"]}


def test_tool_use_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_eventStream(
                {"messageStart": {"role": "assistant"}},
                {
                    "contentBlockStart": {
                        "contentBlockIndex": 0,
                        "start": {
                            "toolUse": {"toolUseId": "tool-1", "name": "get_weather"}
                        },
                    }
                },
                {
                    "contentBlockDelta": {
                        "contentBlockIndex": 0,
                        "delta": {"toolUse": {"input": '{"city":'}},
                    }
                },
                {
                    "contentBlockDelta": {
                        "contentBlockIndex": 0,
                        "delta": {"toolUse": {"input": '"SF"}'}},
                    }
                },
                {"contentBlockStop": {"contentBlockIndex": 0}},
                {"messageStop": {"stopReason": "tool_use"}},
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(bedrock.stream, MODEL, CONTEXT, {"env": ENV}))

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
    assert message["content"] == [
        {
            "type": "toolCall",
            "id": "tool-1",
            "name": "get_weather",
            "arguments": {"city": "SF"},
        }
    ]


def test_thinking_signature_and_redacted_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    encrypted = b"encrypted-reasoning"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_eventStream(
                {"messageStart": {"role": "assistant"}},
                {
                    "contentBlockDelta": {
                        "contentBlockIndex": 0,
                        "delta": {"reasoningContent": {"text": "thinking..."}},
                    }
                },
                {
                    "contentBlockDelta": {
                        "contentBlockIndex": 0,
                        "delta": {"reasoningContent": {"signature": "sig-1"}},
                    }
                },
                {"contentBlockStop": {"contentBlockIndex": 0}},
                {
                    "contentBlockDelta": {
                        "contentBlockIndex": 1,
                        "delta": {
                            "reasoningContent": {
                                "redactedContent": base64.b64encode(encrypted).decode()
                            }
                        },
                    }
                },
                {"contentBlockStop": {"contentBlockIndex": 1}},
                {"messageStop": {"stopReason": "end_turn"}},
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(bedrock.stream, MODEL, CONTEXT, {"env": ENV}))

    message = events[-1]["message"]
    assert message["content"] == [
        {"type": "thinking", "thinking": "thinking...", "thinkingSignature": "sig-1"},
        {
            "type": "thinking",
            "thinking": bedrock.REDACTED_THINKING_PLACEHOLDER,
            "thinkingSignature": base64.b64encode(encrypted).decode(),
            "redacted": True,
        },
    ]
    types = [event["type"] for event in events]
    assert types.count("thinking_start") == 2
    assert types.count("thinking_end") == 2
    assert [
        event["delta"] for event in events if event["type"] == "thinking_delta"
    ] == ["thinking...", bedrock.REDACTED_THINKING_PLACEHOLDER]


def test_bearer_token_skips_signing(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_eventStream(
                {"messageStart": {"role": "assistant"}},
                {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "x"}}},
                {"contentBlockStop": {"contentBlockIndex": 0}},
                {"messageStop": {"stopReason": "end_turn"}},
            ),
        )

    requests = _install_transport(monkeypatch, handler)
    events = _run(
        partial(
            bedrock.stream,
            MODEL,
            CONTEXT,
            {"bearerToken": "bedrock-token", "env": {}},
        )
    )

    assert events[-1]["type"] == "done"
    request = requests[0]
    assert request.headers["authorization"] == "Bearer bedrock-token"
    assert "x-amz-date" not in request.headers


def test_skip_auth_signs_with_dummy_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_eventStream(
                {"messageStart": {"role": "assistant"}},
                {"messageStop": {"stopReason": "end_turn"}},
            ),
        )

    requests = _install_transport(monkeypatch, handler)
    events = _run(
        partial(
            bedrock.stream,
            MODEL,
            CONTEXT,
            {"env": {"AWS_BEDROCK_SKIP_AUTH": "1"}},
        )
    )

    assert events[-1]["type"] == "done"
    assert "dummy-access-key" in requests[0].headers["authorization"]


def test_http_error_uses_service_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            headers={"x-amzn-errortype": "ValidationException:http://internal"},
            json={"message": "bad input"},
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(bedrock.stream, MODEL, CONTEXT, {"env": ENV}))

    assert events[-1]["type"] == "error"
    error = events[-1]["error"]
    assert error["stopReason"] == "error"
    assert error["errorMessage"].startswith("Validation error: ")
    diagnostic = error["diagnostics"][-1]
    assert diagnostic["type"] == "bedrock_response_failure"
    assert diagnostic["details"]["status"] == 400
    assert diagnostic["details"]["errorCode"] == "ValidationException"


def test_mid_stream_exception_reports_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_eventStream(
                {"messageStart": {"role": "assistant"}},
                {"throttlingException": {"message": "slow down"}},
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(bedrock.stream, MODEL, CONTEXT, {"env": ENV}))

    assert events[-1]["type"] == "error"
    assert events[-1]["error"]["errorMessage"] == "Throttling error: slow down"


def test_stream_without_stop_reason_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_eventStream({"messageStart": {"role": "assistant"}}),
        )

    _install_transport(monkeypatch, handler)
    events = _run(partial(bedrock.stream, MODEL, CONTEXT, {"env": ENV}))

    assert events[-1]["type"] == "error"
    assert "without a stop reason" in events[-1]["error"]["errorMessage"]


def test_stream_simple_serializes_thinking_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_eventStream(
                {"messageStart": {"role": "assistant"}},
                {"messageStop": {"stopReason": "end_turn"}},
            ),
        )

    _install_transport(monkeypatch, handler)
    _run(
        partial(
            bedrock.stream_simple, MODEL, CONTEXT, {"env": ENV, "reasoning": "high"}
        )
    )

    fields = bodies[0]["additionalModelRequestFields"]
    assert fields["thinking"]["type"] == "enabled"
    assert fields["thinking"]["display"] == "summarized"
    # The budget is capped so 1024 answer tokens remain under the model ceiling.
    assert fields["thinking"]["budget_tokens"] == min(16384, MODEL["maxTokens"] - 1024)
    assert fields["anthropic_beta"] == ["interleaved-thinking-2025-05-14"]


def test_adaptive_thinking_for_opus_4_6(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_eventStream(
                {"messageStart": {"role": "assistant"}},
                {"messageStop": {"stopReason": "end_turn"}},
            ),
        )

    _install_transport(monkeypatch, handler)
    model: Any = {
        **MODEL,
        "id": "us.anthropic.claude-opus-4-6-v1:0",
        "name": "Opus 4.6",
    }
    _run(
        partial(
            bedrock.stream_simple, model, CONTEXT, {"env": ENV, "reasoning": "medium"}
        )
    )

    fields = bodies[0]["additionalModelRequestFields"]
    assert fields["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert fields["output_config"] == {"effort": "medium"}
    # Opus 4.6 rejects thinking.block_binding.
    assert "anthropic_beta" not in fields


def test_system_prompt_tool_config_and_cache_points(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_eventStream(
                {"messageStart": {"role": "assistant"}},
                {"messageStop": {"stopReason": "end_turn"}},
            ),
        )

    _install_transport(monkeypatch, handler)
    context: Any = {
        "messages": [
            {
                "role": "system",
                "content": "Be brief",
                "toolsAdded": [TOOL],
                "timestamp": 0,
            },
            {"role": "user", "content": "hi", "timestamp": 1},
        ]
    }
    _run(
        partial(
            bedrock.stream,
            MODEL,
            context,
            {
                "env": ENV,
                "cacheRetention": "long",
                "toolChoice": "auto",
                "temperature": 0.2,
            },
        )
    )

    body = bodies[0]
    assert body["system"] == [
        {"text": "Be brief"},
        {"cachePoint": {"type": "default", "ttl": "1h"}},
    ]
    assert body["inferenceConfig"] == {
        "maxTokens": MODEL["maxTokens"],
        "temperature": 0.2,
    }
    tools = bedrock.convert_tool_config([TOOL], "auto", supports_strict_mode=False)
    assert body["toolConfig"] == tools


def test_tool_results_are_grouped_and_images_encoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_eventStream(
                {"messageStart": {"role": "assistant"}},
                {"messageStop": {"stopReason": "end_turn"}},
            ),
        )

    _install_transport(monkeypatch, handler)
    context: Any = {
        "messages": [
            {"role": "user", "content": "look", "timestamp": 1},
            {
                "role": "assistant",
                "content": [
                    {"type": "toolCall", "id": "call-1", "name": "a", "arguments": {}},
                    {"type": "toolCall", "id": "call-2", "name": "b", "arguments": {}},
                ],
                "api": "bedrock-converse-stream",
                "provider": "amazon-bedrock",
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
                "toolName": "a",
                "content": [
                    {"type": "image", "mimeType": "image/png", "data": "aGVsbG8="},
                    {"type": "text", "text": "result"},
                ],
                "isError": False,
                "timestamp": 3,
            },
            {
                "role": "toolResult",
                "toolCallId": "call-2",
                "toolName": "b",
                "content": [{"type": "text", "text": "second"}],
                "isError": True,
                "timestamp": 4,
            },
        ]
    }

    _run(
        partial(bedrock.stream, MODEL, context, {"env": ENV, "cacheRetention": "none"})
    )

    messages = bodies[0]["messages"]
    assert [message["role"] for message in messages] == ["user", "assistant", "user"]
    toolMessage = messages[2]
    assert [result["toolResult"]["toolUseId"] for result in toolMessage["content"]] == [
        "call-1",
        "call-2",
    ]
    assert toolMessage["content"][0]["toolResult"]["content"] == [
        {"image": {"source": {"bytes": "aGVsbG8="}, "format": "png"}},
        {"text": "result"},
    ]
    assert toolMessage["content"][1]["toolResult"]["status"] == "error"


def test_region_and_endpoint_resolution() -> None:
    assert (
        bedrock.get_standard_bedrock_endpoint_region(
            "https://bedrock-runtime.eu-central-1.amazonaws.com"
        )
        == "eu-central-1"
    )
    assert (
        bedrock.get_standard_bedrock_endpoint_region("https://proxy.example.com")
        is None
    )
    assert bedrock.should_use_explicit_bedrock_endpoint(
        "https://bedrock-runtime.us-east-1.amazonaws.com", None, False
    )
    assert not bedrock.should_use_explicit_bedrock_endpoint(
        "https://bedrock-runtime.us-east-1.amazonaws.com", "eu-west-1", True
    )
    assert bedrock.should_use_explicit_bedrock_endpoint(
        "https://proxy.example.com", None, True
    )


def test_custom_headers_skip_reserved_names(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_eventStream(
                {"messageStart": {"role": "assistant"}},
                {"messageStop": {"stopReason": "end_turn"}},
            ),
        )

    requests = _install_transport(monkeypatch, handler)
    _run(
        partial(
            bedrock.stream,
            MODEL,
            CONTEXT,
            {
                "env": ENV,
                "headers": {
                    "x-custom": "yes",
                    "x-amz-foo": "no",
                    "Authorization": "caller-value",
                },
            },
        )
    )

    headers = requests[0].headers
    assert headers["x-custom"] == "yes"
    assert "x-amz-foo" not in headers
    # SigV4 owns the authorization header, and the custom header is signed.
    assert headers["authorization"].startswith("AWS4-HMAC-SHA256")
    assert "x-custom" in headers["authorization"]

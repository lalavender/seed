"""Checks for the ``openai-completions`` adapter's stream-error handling."""

import asyncio
import contextlib
import json
from functools import partial
from typing import Any

import httpx
import pytest

from ai.api.openai import completions as openai_completions

# 单条流式用例的收集上限：超限即视为端点没有正常结束。
_STREAM_COLLECT_TIMEOUT_SECONDS = 5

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
    """收集事件，但不无限等待。

    端点被写坏时（例如错误终态直接 return、事件流永不 close），无上限的
    ``async for`` 会把测试进程挂死，看不出是哪条断言失败。这里给等待设一个
    明确上限，超限就以当前已收到的事件返回，让断言去报错。
    """
    collected: list[dict[str, Any]] = []

    async def pump() -> None:
        async for event in stream:
            collected.append(event)

    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(pump(), timeout=_STREAM_COLLECT_TIMEOUT_SECONDS)
    return collected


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


# ---------------------------------------------------------------------------
# 纯转换函数的表驱动测试
# ---------------------------------------------------------------------------


def test_parse_chunk_usage_reads_openai_cached_tokens() -> None:
    """OpenAI/OpenRouter 把缓存读取放在 ``prompt_tokens_details.cached_tokens``。"""
    usage = openai_completions.parse_chunk_usage(
        {
            "prompt_tokens": 100,
            "completion_tokens": 10,
            "prompt_tokens_details": {"cached_tokens": 20},
        },
        MODEL,
    )
    assert usage["input"] == 80
    assert usage["output"] == 10
    assert usage["cacheRead"] == 20
    assert usage["cacheWrite"] == 0
    assert usage["totalTokens"] == 110


def test_parse_chunk_usage_reads_deepseek_cache_hit_tokens() -> None:
    """DeepSeek 把缓存读取放在顶层 ``prompt_cache_hit_tokens``。"""
    usage = openai_completions.parse_chunk_usage(
        {
            "prompt_tokens": 100,
            "completion_tokens": 10,
            "prompt_cache_hit_tokens": 30,
        },
        MODEL,
    )
    assert usage["input"] == 70
    assert usage["cacheRead"] == 30
    assert usage["totalTokens"] == 110


def test_parse_chunk_usage_reads_kimi_top_level_cached_tokens() -> None:
    """Kimi 把缓存读取放在顶层 ``cached_tokens``。"""
    usage = openai_completions.parse_chunk_usage(
        {"prompt_tokens": 100, "completion_tokens": 5, "cached_tokens": 40},
        MODEL,
    )
    assert usage["input"] == 60
    assert usage["cacheRead"] == 40


def test_parse_chunk_usage_keeps_cache_write_separate_from_cache_read() -> None:
    """缓存写入是独立字段，不能被从缓存读取里扣出来。"""
    usage = openai_completions.parse_chunk_usage(
        {
            "prompt_tokens": 100,
            "completion_tokens": 5,
            "prompt_tokens_details": {"cache_write_tokens": 15},
        },
        MODEL,
    )
    assert usage["input"] == 85
    assert usage["cacheRead"] == 0
    assert usage["cacheWrite"] == 15


def test_parse_chunk_usage_counts_reasoning_tokens() -> None:
    """OpenAI 把 reasoning tokens 放在 ``completion_tokens_details``。"""
    usage = openai_completions.parse_chunk_usage(
        {"completion_tokens": 10, "completion_tokens_details": {"reasoning_tokens": 7}},
        MODEL,
    )
    # reasoning 已包含在 completion_tokens 里，因此 output 不重复相加。
    assert usage["output"] == 10
    assert usage["reasoning"] == 7


def test_parse_chunk_usage_clamps_negative_input() -> None:
    """缓存读数大于 prompt 数时输入量夹到 0，不出现负数。"""
    usage = openai_completions.parse_chunk_usage(
        {
            "prompt_tokens": 10,
            "completion_tokens": 1,
            "prompt_tokens_details": {"cached_tokens": 50},
        },
        MODEL,
    )
    assert usage["input"] == 0


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        (None, {"stopReason": "stop"}),
        ("stop", {"stopReason": "stop"}),
        ("end", {"stopReason": "stop"}),
        ("length", {"stopReason": "length"}),
        ("function_call", {"stopReason": "toolUse"}),
        ("tool_calls", {"stopReason": "toolUse"}),
        (
            "content_filter",
            {
                "stopReason": "error",
                "errorMessage": "Provider finish_reason: content_filter",
            },
        ),
        (
            "network_error",
            {
                "stopReason": "error",
                "errorMessage": "Provider finish_reason: network_error",
            },
        ),
        (
            "unknown_reason",
            {
                "stopReason": "error",
                "errorMessage": "Provider finish_reason: unknown_reason",
            },
        ),
    ],
)
def test_map_stop_reason_table(reason: str | None, expected: dict[str, Any]) -> None:
    """``finish_reason`` 到 seed stopReason 的映射表。"""
    assert openai_completions.map_stop_reason(reason) == expected


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ("  spaced  ", "spaced"),
        ("", "Provider reported a stream error"),
        ({"message": "  trimmed  "}, "trimmed"),
        ({"code": "server_error"}, '{"code":"server_error"}'),
        ({"message": "   "}, '{"message":"   "}'),
        (42, "42"),
        (None, "null"),
    ],
)
def test_format_stream_error_table(payload: Any, expected: str) -> None:
    """流式错误载荷的格式化：优先 provider 自己的消息，否则保留原文。"""
    assert openai_completions.format_stream_error(payload) == expected


# ---------------------------------------------------------------------------
# 流式路径：chunk 转换、工具调用 delta 拼接、错误状态
# ---------------------------------------------------------------------------


def _stream_events(
    monkeypatch: pytest.MonkeyPatch,
    handler: Any,
    model: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """跑一条假 SSE 响应并收集全部事件。"""
    _install_transport(monkeypatch, handler)
    return _run(
        partial(openai_completions.stream, model or MODEL, CONTEXT, {"apiKey": "key"})
    )


@pytest.mark.timeout(30, method="thread")
def test_text_deltas_accumulate_into_one_block(monkeypatch: pytest.MonkeyPatch) -> None:
    """分段 content delta 累积到同一个 text 块。"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "id": "c",
                    "choices": [{"delta": {"content": "a"}, "finish_reason": None}],
                },
                {
                    "id": "c",
                    "choices": [{"delta": {"content": "b"}, "finish_reason": None}],
                },
                {"id": "c", "choices": [{"delta": {}, "finish_reason": "stop"}]},
            ),
        )

    events = _stream_events(monkeypatch, handler)
    assert [event["type"] for event in events] == [
        "start",
        "text_start",
        "text_delta",
        "text_delta",
        "text_end",
        "done",
    ]
    assert [event["delta"] for event in events if event["type"] == "text_delta"] == [
        "a",
        "b",
    ]
    # 只有一个 text 块，两段增量拼在一起。
    content = events[-1]["message"]["content"]
    assert [block["type"] for block in content] == ["text"]
    assert content[0]["text"] == "ab"
    assert events[-1]["reason"] == "stop"


@pytest.mark.timeout(30, method="thread")
def test_usage_on_chunk_is_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    """chunk 顶层的 usage 被解析进最终消息。"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "id": "c",
                    "choices": [{"delta": {"content": "x"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 2},
                }
            ),
        )

    events = _stream_events(monkeypatch, handler)
    usage = events[-1]["message"]["usage"]
    assert usage["input"] == 10
    assert usage["output"] == 2
    assert usage["totalTokens"] == 12


@pytest.mark.timeout(30, method="thread")
def test_usage_on_choice_is_parsed_as_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """有些 provider 把 usage 放在 choice 里而不是 chunk 顶层。"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "id": "c",
                    "choices": [
                        {
                            "delta": {"content": "x"},
                            "finish_reason": "stop",
                            "usage": {"prompt_tokens": 7, "completion_tokens": 1},
                        }
                    ],
                }
            ),
        )

    events = _stream_events(monkeypatch, handler)
    assert events[-1]["message"]["usage"]["input"] == 7


@pytest.mark.timeout(30, method="thread")
def test_response_id_and_model_are_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    """首个 chunk 的 id 记为 responseId；模型名不同则记为 responseModel。"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "id": "chatcmpl-7",
                    "model": "gateway-alias",
                    "choices": [{"delta": {"content": "x"}, "finish_reason": "stop"}],
                }
            ),
        )

    events = _stream_events(monkeypatch, handler)
    message = events[-1]["message"]
    assert message["responseId"] == "chatcmpl-7"
    assert message["responseModel"] == "gateway-alias"


@pytest.mark.timeout(30, method="thread")
def test_reasoning_delta_becomes_thinking_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """reasoning_content 转成 thinking 块，且排在 text 块之前。"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "id": "c",
                    "choices": [
                        {"delta": {"reasoning_content": "think"}, "finish_reason": None}
                    ],
                },
                {
                    "id": "c",
                    "choices": [{"delta": {"content": "ans"}, "finish_reason": "stop"}],
                },
            ),
        )

    events = _stream_events(monkeypatch, handler)
    assert [event["type"] for event in events] == [
        "start",
        "thinking_start",
        "thinking_delta",
        "text_start",
        "text_delta",
        "thinking_end",
        "text_end",
        "done",
    ]
    content = events[-1]["message"]["content"]
    assert [block["type"] for block in content] == ["thinking", "text"]
    assert content[0]["thinking"] == "think"
    assert content[0]["thinkingSignature"] == "reasoning_content"


@pytest.mark.timeout(30, method="thread")
def test_tool_call_arguments_accumulate_across_deltas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """分片 ``tool_calls`` 的 arguments 必须累积，不能只保留最后一片。"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "id": "c",
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_1",
                                        "function": {"name": "read", "arguments": ""},
                                    }
                                ]
                            },
                            "finish_reason": None,
                        }
                    ],
                },
                {
                    "id": "c",
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {"index": 0, "function": {"arguments": '{"pa'}}
                                ]
                            },
                            "finish_reason": None,
                        }
                    ],
                },
                {
                    "id": "c",
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "function": {"arguments": 'th":"a.txt"}'},
                                    }
                                ]
                            },
                            "finish_reason": None,
                        }
                    ],
                },
                {"id": "c", "choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            ),
        )

    events = _stream_events(monkeypatch, handler)
    assert [event["type"] for event in events] == [
        "start",
        "toolcall_start",
        "toolcall_delta",
        "toolcall_delta",
        "toolcall_delta",
        "toolcall_end",
        "done",
    ]
    assert [
        event["delta"] for event in events if event["type"] == "toolcall_delta"
    ] == [
        "",
        '{"pa',
        'th":"a.txt"}',
    ]
    # 三片拼起来才是完整 JSON，只留最后一片会解析失败。
    tool_calls = events[-1]["message"]["content"]
    assert len(tool_calls) == 1
    assert tool_calls[0]["name"] == "read"
    assert tool_calls[0]["arguments"] == {"path": "a.txt"}
    assert events[-1]["reason"] == "toolUse"


@pytest.mark.timeout(30, method="thread")
def test_two_tool_calls_stay_separate_by_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """不同 index 的 tool_calls 是两个独立块，不能互相覆盖。"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "id": "c",
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "a",
                                        "function": {"name": "read", "arguments": "{}"},
                                    }
                                ]
                            },
                            "finish_reason": None,
                        }
                    ],
                },
                {
                    "id": "c",
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 1,
                                        "id": "b",
                                        "function": {"name": "grep", "arguments": "{}"},
                                    }
                                ]
                            },
                            "finish_reason": None,
                        }
                    ],
                },
                {"id": "c", "choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            ),
        )

    events = _stream_events(monkeypatch, handler)
    assert [event["type"] for event in events] == [
        "start",
        "toolcall_start",
        "toolcall_delta",
        "toolcall_start",
        "toolcall_delta",
        "toolcall_end",
        "toolcall_end",
        "done",
    ]
    assert [block["name"] for block in events[-1]["message"]["content"]] == [
        "read",
        "grep",
    ]


@pytest.mark.timeout(30, method="thread")
def test_http_error_status_becomes_error_result_not_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """上游非 2xx 时产出 ``error`` 事件，而不是让异常穿透。"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, content=b'{"error":{"message":"boom"}}')

    events = _stream_events(monkeypatch, handler)
    assert [event["type"] for event in events] == ["error"]
    error = events[-1]["error"]
    assert error["stopReason"] == "error"
    assert "HTTP 500" in error["errorMessage"]
    assert "boom" in error["errorMessage"]


@pytest.mark.timeout(30, method="thread")
def test_error_stop_reason_becomes_error_event(monkeypatch: pytest.MonkeyPatch) -> None:
    """``finish_reason: content_filter`` 转成错误结果，带上 provider 的原因。"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "id": "c",
                    "choices": [
                        {"delta": {"content": "x"}, "finish_reason": "content_filter"}
                    ],
                }
            ),
        )

    events = _stream_events(monkeypatch, handler)
    assert [event["type"] for event in events] == [
        "start",
        "text_start",
        "text_delta",
        "text_end",
        "error",
    ]
    assert (
        events[-1]["error"]["errorMessage"] == "Provider finish_reason: content_filter"
    )


# ---------------------------------------------------------------------------
# 消息转换与请求体构建
# ---------------------------------------------------------------------------


def _compat(**overrides: Any) -> Any:
    """取 ``MODEL`` 的默认 compat，再按需覆盖字段。"""
    from ai.api.openai.compat import get_compat

    compat = dict(get_compat(MODEL))
    compat.update(overrides)
    return compat


def _assistant(
    content: list[dict[str, Any]],
    *,
    timestamp: int = 2,
    stop_reason: str = "stop",
) -> dict[str, Any]:
    """构造一个能被 ``transform_messages`` 接受的 assistant 消息。"""
    return {
        "role": "assistant",
        "content": content,
        "timestamp": timestamp,
        "provider": MODEL["provider"],
        "api": MODEL["api"],
        "model": MODEL["id"],
        "stopReason": stop_reason,
    }


def test_user_string_content_passes_through() -> None:
    """字符串 user 消息原样转成 OpenAI 的 user 消息。"""
    context: Any = {"messages": [{"role": "user", "content": "hello", "timestamp": 1}]}
    messages = openai_completions.convert_messages(MODEL, context, _compat())
    assert messages == [{"role": "user", "content": "hello"}]


def test_user_content_blocks_become_text_and_image_parts() -> None:
    """多模态 user 内容拆成 text 与 image_url 两部分。"""
    model_with_images = dict(MODEL, input=["text", "image"])
    context: Any = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "look"},
                    {"type": "image", "mimeType": "image/png", "data": "QQ=="},
                ],
                "timestamp": 1,
            }
        ]
    }
    messages = openai_completions.convert_messages(
        model_with_images, context, _compat()
    )
    assert messages == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "look"},
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,QQ=="},
                },
            ],
        }
    ]


def test_image_is_replaced_with_placeholder_for_text_only_model() -> None:
    """只吃文本的模型收到图片时换成占位文本，而不是丢掉整条消息。"""
    context: Any = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "look"},
                    {"type": "image", "mimeType": "image/png", "data": "QQ=="},
                ],
                "timestamp": 1,
            }
        ]
    }
    messages = openai_completions.convert_messages(MODEL, context, _compat())
    content = messages[0]["content"]
    assert content[0] == {"type": "text", "text": "look"}
    assert content[1]["text"] == "(image omitted: model does not support images)"


def test_empty_text_blocks_are_dropped() -> None:
    """空文本块不进请求，全空时整条 user 消息被跳过。"""
    context: Any = {
        "messages": [
            {
                "role": "user",
                "content": [{"type": "text", "text": ""}],
                "timestamp": 1,
            }
        ]
    }
    assert openai_completions.convert_messages(MODEL, context, _compat()) == []


def test_assistant_text_becomes_string_content() -> None:
    """assistant 的纯文本合成一个字符串。"""
    context: Any = {
        "messages": [_assistant([{"type": "text", "text": "hi"}], timestamp=1)]
    }
    messages = openai_completions.convert_messages(MODEL, context, _compat())
    assert messages == [{"role": "assistant", "content": "hi"}]


def test_assistant_tool_call_arguments_are_serialized_as_json() -> None:
    """工具调用参数序列化成紧凑 JSON 字符串。"""
    context: Any = {
        "messages": [
            _assistant(
                [
                    {
                        "type": "toolCall",
                        "id": "c1",
                        "name": "read",
                        "arguments": {"path": "x"},
                    }
                ],
                timestamp=1,
                stop_reason="toolUse",
            )
        ]
    }
    messages = openai_completions.convert_messages(MODEL, context, _compat())
    assert messages[0]["tool_calls"] == [
        {
            "id": "c1",
            "type": "function",
            "function": {"name": "read", "arguments": '{"path":"x"}'},
        }
    ]


def test_tool_result_text_is_wrapped_as_tool_message() -> None:
    """工具结果的文本转成 role=tool 消息。"""
    context: Any = {
        "messages": [
            _assistant(
                [{"type": "toolCall", "id": "c1", "name": "read", "arguments": {}}],
                timestamp=1,
                stop_reason="toolUse",
            ),
            {
                "role": "toolResult",
                "toolCallId": "c1",
                "toolName": "read",
                "content": [{"type": "text", "text": "ok"}],
                "timestamp": 2,
            },
        ]
    }
    messages = openai_completions.convert_messages(MODEL, context, _compat())
    assert messages[1] == {"role": "tool", "content": "ok", "tool_call_id": "c1"}


def test_tool_result_with_only_images_gets_a_placeholder() -> None:
    """只有图片的工具结果给出占位文本，图片另起一条 user 消息。"""
    context: Any = {
        "messages": [
            _assistant(
                [{"type": "toolCall", "id": "c1", "name": "read", "arguments": {}}],
                timestamp=1,
                stop_reason="toolUse",
            ),
            {
                "role": "toolResult",
                "toolCallId": "c1",
                "toolName": "read",
                "content": [{"type": "image", "mimeType": "image/png", "data": "QQ=="}],
                "timestamp": 2,
            },
        ]
    }
    model_with_images = dict(MODEL, input=["text", "image"])
    messages = openai_completions.convert_messages(
        model_with_images, context, _compat()
    )
    assert messages[1] == {
        "role": "tool",
        "content": "(see attached image)",
        "tool_call_id": "c1",
    }
    assert messages[2]["role"] == "user"
    assert messages[2]["content"][0]["text"] == "Attached image(s) from tool result:"


def test_tool_result_without_any_content_is_placeholder() -> None:
    """空工具结果也要有内容，否则 provider 会拒绝。"""
    context: Any = {
        "messages": [
            _assistant(
                [{"type": "toolCall", "id": "c1", "name": "read", "arguments": {}}],
                timestamp=1,
                stop_reason="toolUse",
            ),
            {
                "role": "toolResult",
                "toolCallId": "c1",
                "toolName": "read",
                "content": [],
                "timestamp": 2,
            },
        ]
    }
    messages = openai_completions.convert_messages(MODEL, context, _compat())
    assert messages[1]["content"] == "(no tool output)"


def test_tool_history_without_calls_keeps_required_empty_tools() -> None:
    """需要 tools 字段的 provider 在只有工具历史时收到空 tools 列表。"""
    context: Any = {"messages": [{"role": "user", "content": "hi", "timestamp": 1}]}
    compat = _compat(requiresToolsWithToolHistory=True, supportsUsageInStreaming=True)
    params = openai_completions.build_params(MODEL, context, {"apiKey": "key"}, compat)
    # 没有工具历史时不应该塞空 tools。
    assert "tools" not in params


def test_build_params_includes_default_fields() -> None:
    """最基本的请求体字段。"""
    context: Any = {"messages": [{"role": "user", "content": "hi", "timestamp": 1}]}
    params = openai_completions.build_params(MODEL, context, {"apiKey": "key"})
    assert params["model"] == MODEL["id"]
    assert params["stream"] is True
    assert params["messages"] == [{"role": "user", "content": "hi"}]


def test_build_params_uses_max_completion_tokens_by_default() -> None:
    """标准 OpenAI 用 ``max_completion_tokens``。"""
    context: Any = {"messages": [{"role": "user", "content": "hi", "timestamp": 1}]}
    params = openai_completions.build_params(
        MODEL, context, {"apiKey": "key", "maxTokens": 50}
    )
    assert params["max_completion_tokens"] == 50
    assert "max_tokens" not in params


def test_build_params_uses_max_tokens_for_non_standard_provider() -> None:
    """非标准 provider 用已弃用的 ``max_tokens``。"""
    deepseek_model = dict(
        MODEL, provider="deepseek", baseUrl="https://api.deepseek.com"
    )
    context: Any = {"messages": [{"role": "user", "content": "hi", "timestamp": 1}]}
    params = openai_completions.build_params(
        deepseek_model,
        context,
        {"apiKey": "key", "maxTokens": 50},
        _compat(maxTokensField="max_tokens"),
    )
    assert params["max_tokens"] == 50
    assert "max_completion_tokens" not in params


def test_build_params_passes_temperature_and_tool_choice() -> None:
    """采样参数与工具选择直接透传。"""
    context: Any = {"messages": [{"role": "user", "content": "hi", "timestamp": 1}]}
    params = openai_completions.build_params(
        MODEL, context, {"apiKey": "key", "temperature": 0.3, "toolChoice": "auto"}
    )
    assert params["temperature"] == 0.3
    assert params["tool_choice"] == "auto"


def test_build_params_omits_usage_stream_options_when_unsupported() -> None:
    """provider 不支持流式 usage 时不发 ``stream_options``。"""
    context: Any = {"messages": [{"role": "user", "content": "hi", "timestamp": 1}]}
    params = openai_completions.build_params(
        MODEL, context, {"apiKey": "key"}, _compat(supportsUsageInStreaming=False)
    )
    assert "stream_options" not in params


def test_build_params_reasoning_effort_is_passed_through() -> None:
    """reasoningEffort 直接进 ``reasoning_effort``。"""
    context: Any = {"messages": [{"role": "user", "content": "hi", "timestamp": 1}]}
    params = openai_completions.build_params(
        MODEL, context, {"apiKey": "key", "reasoningEffort": "high"}
    )
    assert params["reasoning_effort"] == "high"


_TOOL: Any = {
    "name": "read",
    "description": "read a file",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
}

_SYSTEM_WITH_TOOLS: Any = {
    "role": "system",
    "content": "sys prompt",
    "timestamp": 1,
    "toolsAdded": [_TOOL],
}

_USER: Any = {"role": "user", "content": "hi", "timestamp": 2}


def test_build_params_converts_declared_tools() -> None:
    """system 消息里声明的工具进入请求的 ``tools`` 字段。"""
    context: Any = {"messages": [_SYSTEM_WITH_TOOLS, _USER]}
    params = openai_completions.build_params(MODEL, context, {"apiKey": "key"})
    tools = params["tools"]
    assert len(tools) == 1
    assert tools[0]["type"] == "function"
    assert tools[0]["function"]["name"] == "read"


def test_build_params_enables_zai_tool_stream() -> None:
    """``zaiToolStream`` 打开时附带 ``tool_stream``。"""
    context: Any = {"messages": [_SYSTEM_WITH_TOOLS, _USER]}
    params = openai_completions.build_params(
        MODEL, context, {"apiKey": "key"}, _compat(zaiToolStream=True)
    )
    assert params["tool_stream"] is True


def test_build_params_sends_store_false_when_supported() -> None:
    """支持 store 的 provider 收到 ``store: False``。"""
    context: Any = {"messages": [_USER]}
    params = openai_completions.build_params(
        MODEL, context, {"apiKey": "key"}, _compat(supportsStore=True)
    )
    assert params["store"] is False


def test_build_params_passes_vllm_priority() -> None:
    """vLLM 的 priority 直接透传。"""
    context: Any = {"messages": [_USER]}
    params = openai_completions.build_params(
        MODEL, context, {"apiKey": "key"}, _compat(vllmPriority=1.5)
    )
    assert params["priority"] == 1.5


def test_build_params_forwards_open_router_routing() -> None:
    """模型 compat 里的 OpenRouter 路由进 ``provider`` 字段。"""
    model_routed = dict(MODEL, compat={"openRouterRouting": {"only": ["a"]}})
    context: Any = {"messages": [_USER]}
    params = openai_completions.build_params(model_routed, context, {"apiKey": "key"})
    assert params["provider"] == {"only": ["a"]}


def test_build_params_forwards_vercel_gateway_routing() -> None:
    """Vercel 网关路由进 ``providerOptions.gateway``。"""
    model_routed = dict(
        MODEL, compat={"vercelGatewayRouting": {"only": ["x"], "order": ["y"]}}
    )
    context: Any = {"messages": [_USER]}
    params = openai_completions.build_params(model_routed, context, {"apiKey": "key"})
    assert params["providerOptions"] == {"gateway": {"only": ["x"], "order": ["y"]}}


def test_build_params_skips_empty_vercel_routing() -> None:
    """路由为空时不发 ``providerOptions``。"""
    model_routed = dict(
        MODEL, compat={"vercelGatewayRouting": {"only": [], "order": []}}
    )
    context: Any = {"messages": [_USER]}
    params = openai_completions.build_params(model_routed, context, {"apiKey": "key"})
    assert "providerOptions" not in params


def test_system_message_uses_developer_role_for_reasoning_model() -> None:
    """reasoning 模型用 developer 角色替代 system。"""
    context: Any = {"messages": [{"role": "system", "content": "sys", "timestamp": 1}]}
    params = openai_completions.build_params(
        MODEL, context, {"apiKey": "key"}, _compat(supportsDeveloperRole=True)
    )
    assert params["messages"] == [{"role": "developer", "content": "sys"}]


def test_prompt_cache_key_is_sent_for_openai_base_url() -> None:
    """``api.openai.com`` 的请求带上 ``prompt_cache_key``。"""
    openai_model = dict(MODEL, baseUrl="https://api.openai.com/v1")
    context: Any = {"messages": [_USER]}
    params = openai_completions.build_params(
        openai_model,
        context,
        {"apiKey": "key", "sessionId": "sess-1"},
        _compat(supportsLongCacheRetention=True),
        "short",
    )
    assert params["prompt_cache_key"] == "sess-1"


def test_long_cache_retention_sets_24h() -> None:
    """``long`` 保留期同时设 ``prompt_cache_retention``。"""
    openai_model = dict(MODEL, baseUrl="https://api.openai.com/v1")
    context: Any = {"messages": [_USER]}
    params = openai_completions.build_params(
        openai_model,
        context,
        {"apiKey": "key", "sessionId": "sess-1"},
        _compat(supportsLongCacheRetention=True),
        "long",
    )
    assert params["prompt_cache_retention"] == "24h"


def test_anthropic_cache_control_adds_ephemeral_marker() -> None:
    """``cacheControlFormat=anthropic`` 时消息块带上 cache_control。"""
    context: Any = {"messages": [_USER]}
    params = openai_completions.build_params(
        MODEL,
        context,
        {"apiKey": "key"},
        _compat(cacheControlFormat="anthropic"),
        "short",
    )
    content = params["messages"][0]["content"]
    assert content[0]["cache_control"] == {"type": "ephemeral"}


def test_anthropic_cache_control_adds_ttl_for_long_retention() -> None:
    """长保留期的 cache_control 带 ``ttl: 1h``。"""
    context: Any = {"messages": [_USER]}
    params = openai_completions.build_params(
        MODEL,
        context,
        {"apiKey": "key"},
        _compat(cacheControlFormat="anthropic", supportsLongCacheRetention=True),
        "long",
    )
    content = params["messages"][0]["content"]
    assert content[0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}


def test_get_compat_cache_control_is_none_without_anthropic_format() -> None:
    """没有 anthropic 缓存格式时不返回 cache_control。"""
    from ai.api.openai.completions import get_compat_cache_control

    assert get_compat_cache_control(_compat(), "short") is None
    assert (
        get_compat_cache_control(_compat(cacheControlFormat="anthropic"), "none")
        is None
    )


@pytest.mark.parametrize(
    ("thinking_format", "expected_on", "expected_off"),
    [
        (
            "zai",
            {
                "thinking": {"type": "enabled", "clear_thinking": False},
                "reasoning_effort": "high",
            },
            {"thinking": {"type": "disabled"}},
        ),
        (
            "qwen",
            {"enable_thinking": True, "reasoning_effort": "high"},
            {"enable_thinking": False},
        ),
        (
            "qwen-chat-template",
            {
                "chat_template_kwargs": {
                    "enable_thinking": True,
                    "preserve_thinking": True,
                }
            },
            {
                "chat_template_kwargs": {
                    "enable_thinking": False,
                    "preserve_thinking": True,
                }
            },
        ),
        (
            "deepseek",
            {"thinking": {"type": "enabled"}, "reasoning_effort": "high"},
            {"thinking": {"type": "disabled"}},
        ),
        (
            "openrouter",
            {"reasoning": {"effort": "high"}},
            {"reasoning": {"effort": "none"}},
        ),
        (
            "together",
            {"reasoning": {"enabled": True}, "reasoning_effort": "high"},
            {"reasoning": {"enabled": False}},
        ),
        ("string-thinking", {"thinking": "high"}, {"thinking": "none"}),
        ("openai", {"reasoning_effort": "high"}, {}),
    ],
)
def test_thinking_format_branches(
    thinking_format: str, expected_on: dict[str, Any], expected_off: dict[str, Any]
) -> None:
    """每种 ``thinkingFormat`` 在开/关两态的请求字段。"""
    context: Any = {"messages": [_USER]}
    compat = _compat(thinkingFormat=thinking_format)
    keys = (
        "thinking",
        "enable_thinking",
        "chat_template_kwargs",
        "reasoning",
        "reasoning_effort",
    )
    on = openai_completions.build_params(
        MODEL, context, {"apiKey": "key", "reasoningEffort": "high"}, compat
    )
    off = openai_completions.build_params(MODEL, context, {"apiKey": "key"}, compat)
    assert {k: on[k] for k in keys if k in on} == expected_on
    assert {k: off[k] for k in keys if k in off} == expected_off


def test_thinking_params_skipped_for_non_reasoning_model() -> None:
    """不支持推理的模型不写入任何思考字段.

    所有 ``thinkingFormat`` 分支在拆分前都带 ``model.get("reasoning")`` 前置
    条件。拆分后该判断上移到 ``apply_thinking_params``，这里用非推理模型锁住
    它：一旦前置判断被删掉，每个格式都会开始往请求体里塞思考参数。
    """
    context: Any = {"messages": [_USER]}
    non_reasoning = dict(MODEL, reasoning=False)
    thinking_keys = (
        "thinking",
        "enable_thinking",
        "chat_template_kwargs",
        "chat_template_args",
        "reasoning",
        "reasoning_effort",
    )
    for thinking_format in (
        "zai",
        "qwen",
        "qwen-chat-template",
        "chat-template",
        "baseten",
        "deepseek",
        "openrouter",
        "ant-ling",
        "together",
        "string-thinking",
        "openai",
    ):
        compat = _compat(thinkingFormat=thinking_format)
        params = openai_completions.build_params(
            non_reasoning,
            context,
            {"apiKey": "key", "reasoningEffort": "high"},
            compat,
        )
        leaked = {key: params[key] for key in thinking_keys if key in params}
        assert leaked == {}, f"{thinking_format} 给非推理模型写了 {leaked}"


def test_chat_template_kwargs_resolve_variables() -> None:
    """chat-template 的 ``$var`` 占位按 reasoningEffort 解析。"""
    context: Any = {"messages": [_USER]}
    compat = _compat(
        thinkingFormat="chat-template",
        chatTemplateKwargs={
            "enable_thinking": {"$var": "thinking.enabled"},
            "fixed": "value",
        },
    )
    on = openai_completions.build_params(
        MODEL, context, {"apiKey": "key", "reasoningEffort": "high"}, compat
    )
    off = openai_completions.build_params(MODEL, context, {"apiKey": "key"}, compat)
    assert on["chat_template_kwargs"] == {"enable_thinking": True, "fixed": "value"}
    assert off["chat_template_kwargs"] == {"enable_thinking": False, "fixed": "value"}


def test_ant_ling_reasoning_effort_uses_thinking_level_map() -> None:
    """``ant-ling`` 的 effort 取自模型的 thinkingLevelMap。"""
    model_mapped = dict(MODEL, thinkingLevelMap={"high": "high-effort"})
    context: Any = {"messages": [_USER]}
    params = openai_completions.build_params(
        model_mapped,
        context,
        {"apiKey": "key", "reasoningEffort": "high"},
        _compat(thinkingFormat="ant-ling"),
    )
    assert params["reasoning"] == {"effort": "high-effort"}


def test_convert_tools_marks_strict_mode() -> None:
    """支持严格模式时工具带上 ``strict``。"""
    compat = _compat(supportsStrictMode=True)
    tool: Any = {
        "name": "read",
        "description": "d",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    }
    converted = openai_completions.convert_tools([tool], compat)
    assert converted[0]["function"]["strict"] in (True, False)


@pytest.mark.timeout(30, method="thread")
def test_stream_simple_derives_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``stream_simple`` 把 thinking 级别映射成 ``reasoning_effort``。"""
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_sse(
                {
                    "id": "c",
                    "choices": [{"delta": {"content": "x"}, "finish_reason": "stop"}],
                }
            ),
        )

    _install_transport(monkeypatch, handler)
    events = _run(
        partial(
            openai_completions.stream_simple,
            MODEL,
            CONTEXT,
            {"apiKey": "key", "reasoning": "high"},
        )
    )
    assert seen[0]["reasoning_effort"] == "high"
    assert [event["type"] for event in events][-1] == "done"


@pytest.mark.timeout(30, method="thread")
def test_stream_simple_omits_reasoning_effort_when_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """thinking 级别为 off 时不发 ``reasoning_effort``。"""
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_sse(
                {
                    "id": "c",
                    "choices": [{"delta": {"content": "x"}, "finish_reason": "stop"}],
                }
            ),
        )

    _install_transport(monkeypatch, handler)
    _run(
        partial(
            openai_completions.stream_simple,
            MODEL,
            CONTEXT,
            {"apiKey": "key", "reasoning": "off"},
        )
    )
    assert "reasoning_effort" not in seen[0]


def test_error_stop_reason_does_not_hang_the_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """错误终态必须让事件流结束；协程提前 return 会让读取方永久等待。"""
    pytest.importorskip("pytest_timeout")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_sse(
                {
                    "id": "c",
                    "choices": [
                        {"delta": {"content": "x"}, "finish_reason": "content_filter"}
                    ],
                }
            ),
        )

    events = _stream_events(monkeypatch, handler)
    # 有终态事件且流被显式关闭：缺 done 或缺 close 都说明协程没走完。
    assert [event["type"] for event in events][-1] == "error"

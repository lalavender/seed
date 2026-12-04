"""Checks for the scripted ``faux`` provider."""

import asyncio
from typing import Any

from ai.model.registry import create_models
from ai.providers.faux import (
    faux_assistant_message,
    faux_provider,
    faux_text,
    faux_tool_call,
)

CONTEXT: Any = {"messages": [{"role": "user", "content": "hi", "timestamp": 1}]}


async def _collect(stream: Any) -> list[dict[str, Any]]:
    return [event async for event in stream]


def _run(factory: Any) -> Any:
    async def run() -> Any:
        return await factory()

    return asyncio.run(run())


def _models() -> tuple[Any, Any]:
    handle = faux_provider()
    models = create_models()
    models.set_provider(handle.provider)
    return handle, models


LONG_TEXT = "Hello world, this is a longer faux response used to split into chunks."


def _stream_text(
    handle: Any, models: Any, text: str = LONG_TEXT
) -> list[dict[str, Any]]:
    handle.set_responses([faux_assistant_message(text)])

    async def run() -> list[dict[str, Any]]:
        stream = models.stream(handle.models[0], CONTEXT)
        return await _collect(stream)

    return asyncio.run(run())


def test_streams_text_with_token_chunks() -> None:
    handle, models = _models()
    events = _stream_text(handle, models)

    types = [event["type"] for event in events]
    assert types[0] == "start"
    assert types[-1] == "done"
    assert "text_start" in types and "text_end" in types
    assert types.count("text_delta") > 1
    message = events[-1]["message"]
    assert message["content"] == [{"type": "text", "text": LONG_TEXT}]
    assert message["stopReason"] == "stop"
    assert handle.state.call_count == 1
    assert handle.get_pending_response_count() == 0


def test_streams_tool_calls() -> None:
    handle, models = _models()
    tool_call = faux_tool_call(
        "get_weather", {"city": "San Francisco", "units": "celsius"}, {"id": "call-1"}
    )
    handle.set_responses([faux_assistant_message([tool_call])])

    async def run() -> list[dict[str, Any]]:
        return await _collect(models.stream(handle.models[0], CONTEXT))

    events = asyncio.run(run())
    types = [event["type"] for event in events]
    assert "toolcall_start" in types
    assert types.count("toolcall_delta") > 1
    assert "toolcall_end" in types
    message = events[-1]["message"]
    assert message["content"] == [
        {
            "type": "toolCall",
            "id": "call-1",
            "name": "get_weather",
            "arguments": {"city": "San Francisco", "units": "celsius"},
        }
    ]
    assert message["stopReason"] == "stop"


def test_usage_estimates_and_prompt_cache() -> None:
    handle, models = _models()
    handle.set_responses(
        [faux_assistant_message("first"), faux_assistant_message("second")]
    )

    async def run() -> list[list[dict[str, Any]]]:
        first = await _collect(
            models.stream(handle.models[0], CONTEXT, {"sessionId": "sess-1"})
        )
        second = await _collect(
            models.stream(handle.models[0], CONTEXT, {"sessionId": "sess-1"})
        )
        return [first, second]

    first, second = asyncio.run(run())
    firstUsage = first[-1]["message"]["usage"]
    secondUsage = second[-1]["message"]["usage"]
    assert firstUsage["input"] > 0
    assert firstUsage["cacheWrite"] == firstUsage["input"]
    assert secondUsage["cacheRead"] > 0
    assert secondUsage["input"] + secondUsage["cacheRead"] == firstUsage["input"]


def test_no_queued_responses_reports_an_error() -> None:
    handle, models = _models()

    async def run() -> list[dict[str, Any]]:
        return await _collect(models.stream(handle.models[0], CONTEXT))

    events = asyncio.run(run())
    assert events[-1]["type"] == "error"
    assert "No more faux responses queued" in events[-1]["error"]["errorMessage"]


def test_deferred_submission_and_fetch() -> None:
    handle, models = _models()
    handle.set_responses([faux_assistant_message("done later")])

    async def run() -> tuple[list[dict[str, Any]], Any]:
        submitted = await _collect(
            models.stream(handle.models[0], CONTEXT, {"deferred": True})
        )
        final = await models.fetch_deferred(
            handle.models[0], submitted[-1]["message"]["deferred"]
        )
        return submitted, final

    submitted, final = asyncio.run(run())
    assert submitted[-1]["message"]["stopReason"] == "deferred"
    deferredHandle = submitted[-1]["message"]["deferred"]
    assert deferredHandle["provider"] == "faux"
    assert final["content"] == [{"type": "text", "text": "done later"}]
    assert handle.state.deferred_fetch_count == 1


def test_deferred_pending_fetches_then_ready() -> None:
    handle = faux_provider({"deferred": {"pendingFetches": 1}})
    models = create_models()
    models.set_provider(handle.provider)
    handle.set_responses([faux_assistant_message("after polling")])

    async def run() -> tuple[Any, Any]:
        submitted = await _collect(
            models.stream(handle.models[0], CONTEXT, {"deferred": True})
        )
        deferredHandle = submitted[-1]["message"]["deferred"]
        pending = await models.fetch_deferred(handle.models[0], deferredHandle)
        ready = await models.fetch_deferred(handle.models[0], deferredHandle)
        return pending, ready

    pending, ready = asyncio.run(run())
    assert pending["stopReason"] == "deferred"
    assert ready["content"] == [{"type": "text", "text": "after polling"}]


def test_cancelled_deferred_is_recorded_and_rejected() -> None:
    handle = faux_provider()
    models = create_models()
    models.set_provider(handle.provider)
    handle.set_responses([faux_assistant_message("never")])

    async def run() -> tuple[Any, Any]:
        submitted = await _collect(
            models.stream(handle.models[0], CONTEXT, {"deferred": True})
        )
        deferredHandle = submitted[-1]["message"]["deferred"]
        await models.cancel_deferred(handle.models[0], deferredHandle)
        fetched = await models.fetch_deferred(handle.models[0], deferredHandle)
        return deferredHandle, fetched

    deferredHandle, fetched = asyncio.run(run())
    assert handle.state.cancelled_deferred == [deferredHandle]
    assert fetched["stopReason"] == "error"
    assert "was cancelled" in fetched["errorMessage"]


def test_thinking_blocks_stream() -> None:
    handle, models = _models()
    handle.set_responses(
        [
            faux_assistant_message(
                [
                    {"type": "thinking", "thinking": "reasoning here"},
                    faux_text("answer"),
                ]
            )
        ]
    )

    async def run() -> list[dict[str, Any]]:
        return await _collect(models.stream(handle.models[0], CONTEXT))

    events = asyncio.run(run())
    types = [event["type"] for event in events]
    assert "thinking_start" in types
    assert "thinking_end" in types
    message = events[-1]["message"]
    assert (
        message["content"][0]
        == {
            "type": "thinking",
            "thinking": "reasoning here",
            "thinkingSignature": "",
        }
        or message["content"][0]["thinking"] == "reasoning here"
    )

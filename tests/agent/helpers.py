"""Shared fakes for the ported test suite."""

import asyncio
from typing import Any

from agent.utils import spawn
from ai.types import empty_usage
from ai.utils.event_stream import AssistantMessageEventStream


def user_message(text: str) -> dict[str, Any]:
    return {"role": "user", "content": [{"type": "text", "text": text}], "timestamp": 1}


def assistant_message(
    text: str = "",
    content: list[Any] | None = None,
    stop_reason: str = "stop",
    usage: dict[str, Any] | None = None,
    error_message: str | None = None,
) -> dict[str, Any]:
    message = {
        "role": "assistant",
        "content": content
        if content is not None
        else ([{"type": "text", "text": text}] if text else []),
        "api": "faux",
        "provider": "faux",
        "model": "faux-1",
        "usage": usage or empty_usage(),
        "stopReason": stop_reason,
        "timestamp": 2,
    }
    if error_message is not None:
        message["errorMessage"] = error_message
    return message


def tool_call(id_: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {"type": "toolCall", "id": id_, "name": name, "arguments": arguments}


def tool_result_message(
    tool_call_id: str, tool_name: str, text: str, is_error: bool = False
) -> dict[str, Any]:
    return {
        "role": "toolResult",
        "toolCallId": tool_call_id,
        "toolName": tool_name,
        "content": [{"type": "text", "text": text}],
        "details": {},
        "isError": is_error,
        "timestamp": 3,
    }


def model(**overrides: Any) -> dict[str, Any]:
    base = {
        "id": "faux-1",
        "name": "Faux",
        "api": "faux",
        "provider": "faux",
        "baseUrl": "",
        "reasoning": False,
        "input": ["text"],
        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
        "contextWindow": 200000,
        "maxTokens": 8192,
    }
    base.update(overrides)
    return base


def stream_from_message(message: dict[str, Any]) -> AssistantMessageEventStream:
    """Build an assistant event stream that emits ``message`` with deltas."""
    stream = AssistantMessageEventStream()
    partial = {**message}
    partial["content"] = []

    async def _run() -> None:
        await asyncio.sleep(0)
        stream.push({"type": "start", "partial": partial})
        for index, block in enumerate(message["content"]):
            if block["type"] == "text":
                partial["content"].append({"type": "text", "text": ""})
                stream.push(
                    {"type": "text_start", "contentIndex": index, "partial": partial}
                )
                partial["content"][index]["text"] += block["text"]
                stream.push(
                    {
                        "type": "text_delta",
                        "contentIndex": index,
                        "delta": block["text"],
                        "partial": partial,
                    }
                )
                stream.push(
                    {
                        "type": "text_end",
                        "contentIndex": index,
                        "content": block["text"],
                        "partial": partial,
                    }
                )
            elif block["type"] == "toolCall":
                partial["content"].append(
                    {
                        "type": "toolCall",
                        "id": block["id"],
                        "name": block["name"],
                        "arguments": {},
                        "partialJson": "",
                    }
                )
                stream.push(
                    {
                        "type": "toolcall_start",
                        "contentIndex": index,
                        "partial": partial,
                    }
                )
                partial["content"][index] = {**block}
                stream.push(
                    {
                        "type": "toolcall_end",
                        "contentIndex": index,
                        "toolCall": partial["content"][index],
                        "partial": partial,
                    }
                )
            elif block["type"] == "thinking":
                partial["content"].append({"type": "thinking", "thinking": ""})
                stream.push(
                    {
                        "type": "thinking_start",
                        "contentIndex": index,
                        "partial": partial,
                    }
                )
                partial["content"][index]["thinking"] += block["thinking"]
                stream.push(
                    {
                        "type": "thinking_delta",
                        "contentIndex": index,
                        "delta": block["thinking"],
                        "partial": partial,
                    }
                )
                stream.push(
                    {
                        "type": "thinking_end",
                        "contentIndex": index,
                        "content": block["thinking"],
                        "partial": partial,
                    }
                )
        final_message = {**message}
        if message["stopReason"] in ("error", "aborted"):
            stream.push(
                {
                    "type": "error",
                    "reason": message["stopReason"],
                    "error": final_message,
                }
            )
        else:
            stream.push(
                {
                    "type": "done",
                    "reason": message["stopReason"],
                    "message": final_message,
                }
            )

    spawn(_run())
    return stream


class FauxModels:
    """``Models`` implementation driven by scripted messages."""

    def __init__(
        self,
        stream_responses: list[Any] | None = None,
        completions: list[Any] | None = None,
    ) -> None:
        self.stream_responses = list(stream_responses or [])
        self.completions = list(completions or [])
        self.stream_calls: list[dict[str, Any]] = []
        self.complete_calls: list[dict[str, Any]] = []

    def stream_simple(
        self, model_: Any, context: Any, options: Any = None
    ) -> AssistantMessageEventStream:
        self.stream_calls.append(
            {"model": model_, "context": context, "options": options}
        )
        if not self.stream_responses:
            raise AssertionError("No scripted stream responses left")
        response = self.stream_responses.pop(0)
        if isinstance(response, dict):
            return stream_from_message(response)
        if callable(response):
            return response(model_, context, options)
        raise AssertionError(f"Unsupported scripted response: {response!r}")

    async def complete_simple(
        self, model_: Any, context: Any, options: Any = None
    ) -> Any:
        self.complete_calls.append(
            {"model": model_, "context": context, "options": options}
        )
        if not self.completions:
            raise AssertionError("No scripted completions left")
        response = self.completions.pop(0)
        if callable(response):
            return response(model_, context, options)
        return response


async def collect(stream: Any) -> tuple[list[Any], Any]:
    events: list[Any] = []
    async for event in stream:
        events.append(event)
    return events, await stream.result()


async def settle() -> None:
    """Let pending fire-and-forget tasks finish."""
    for _ in range(5):
        await asyncio.sleep(0)


def message_text(message: Any) -> str:
    """Flatten a message's text content, for assertions against LLM messages."""
    content = message["content"]
    if isinstance(content, str):
        return content
    return "".join(
        block.get("text", "") for block in content if isinstance(block, dict)
    )

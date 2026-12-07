"""Anthropic server-sent events 解码."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from ...utils.json_parsing import parse_json_with_repair

# ---------------------------------------------------------------------------
# SSE 解码
# ---------------------------------------------------------------------------


@dataclass
class ServerSentEvent:
    """一条解码后的 SSE 事件：事件名、data 拼接结果与原始行."""

    event: str | None
    data: str
    raw: list[str]


ANTHROPIC_MESSAGE_EVENTS = {
    "message_start",
    "message_delta",
    "message_stop",
    "content_block_start",
    "content_block_delta",
    "content_block_stop",
}


def flush_sse_event(state: dict[str, Any]) -> ServerSentEvent | None:
    if not state["event"] and not state["data"]:
        return None
    event = ServerSentEvent(
        event=state["event"],
        data="\n".join(state["data"]),
        raw=[*state["raw"]],
    )
    state["event"] = None
    state["data"] = []
    state["raw"] = []
    return event


def decode_sse_line(line: str, state: dict[str, Any]) -> ServerSentEvent | None:
    if line == "":
        return flush_sse_event(state)

    state["raw"].append(line)
    if line.startswith(":"):
        return None

    delimiter_index = line.find(":")
    field_name = line if delimiter_index == -1 else line[:delimiter_index]
    value = "" if delimiter_index == -1 else line[delimiter_index + 1 :]
    value = value.removeprefix(" ")

    if field_name == "event":
        state["event"] = value
    elif field_name == "data":
        state["data"].append(value)

    return None


async def iterate_sse_messages(
    lines: AsyncIterator[str], signal: Any = None
) -> AsyncIterator[ServerSentEvent]:
    """把原始响应行解码为 server-sent events."""
    state: dict[str, Any] = {"event": None, "data": [], "raw": []}
    async for line in lines:
        if signal is not None and signal.aborted:
            raise RuntimeError("Request was aborted")
        event = decode_sse_line(line, state)
        if event is not None:
            yield event
    trailing_event = flush_sse_event(state)
    if trailing_event is not None:
        yield trailing_event


async def iterate_anthropic_events(
    lines: AsyncIterator[str], signal: Any = None
) -> AsyncIterator[dict[str, Any]]:
    """产出解析后的 Anthropic 消息事件；错误事件会中止流."""
    saw_message_start = False
    saw_message_end = False

    async for sse in iterate_sse_messages(lines, signal):
        if sse.event == "error":
            raise RuntimeError(sse.data)

        if sse.event not in ANTHROPIC_MESSAGE_EVENTS:
            continue

        try:
            event = parse_json_with_repair(sse.data)
            if not isinstance(event, dict):
                raise TypeError("event is not an object")
        except Exception as error:
            raise RuntimeError(
                f"Could not parse Anthropic SSE event {sse.event}: {error}; "
                f"data={sse.data}; raw={'\\n'.join(sse.raw)}"
            ) from error
        if event.get("type") == "message_start":
            saw_message_start = True
        elif event.get("type") == "message_stop":
            saw_message_end = True
        yield event

    if saw_message_start and not saw_message_end:
        raise RuntimeError("Anthropic stream ended before message_stop")

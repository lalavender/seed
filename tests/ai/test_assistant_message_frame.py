"""Checks for the assistant-message frame encoder and reducer."""

from typing import Any

import pytest

from ai.utils.assistant_message_frame import (
    AssistantMessageFrameEncoder,
    reduce_assistant_message_frames,
)

USAGE: Any = {
    "input": 0,
    "output": 0,
    "cacheRead": 0,
    "cacheWrite": 0,
    "totalTokens": 0,
    "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0},
}


def _message() -> Any:
    return {
        "role": "assistant",
        "content": [],
        "api": "test-api",
        "provider": "test-provider",
        "model": "test-model",
        "usage": USAGE,
        "stopReason": "pending",
        "timestamp": 1,
    }


class _Recorder:
    """Encodes each event while the stream is live, like a provider does."""

    def __init__(self) -> None:
        self.encoder = AssistantMessageFrameEncoder()
        self.frames: list[dict[str, Any]] = []

    def send(self, event: dict[str, Any]) -> None:
        frame = self.encoder.encode(event)
        if frame is not None:
            self.frames.append(frame)


def test_text_and_thinking_frames_round_trip() -> None:
    partial = _message()
    recorder = _Recorder()
    recorder.send({"type": "start", "partial": partial})

    text: Any = {"type": "text", "text": ""}
    partial["content"].append(text)
    recorder.send({"type": "text_start", "contentIndex": 0, "partial": partial})
    for delta in ("Hel", "lo"):
        text["text"] += delta
        recorder.send(
            {
                "type": "text_delta",
                "contentIndex": 0,
                "delta": delta,
                "partial": partial,
            }
        )
    text["textSignature"] = "sig-1"
    recorder.send(
        {
            "type": "text_end",
            "contentIndex": 0,
            "content": text["text"],
            "partial": partial,
        }
    )

    thinking: Any = {"type": "thinking", "thinking": ""}
    partial["content"].append(thinking)
    recorder.send({"type": "thinking_start", "contentIndex": 1, "partial": partial})
    thinking["thinking"] = "hmm"
    recorder.send(
        {
            "type": "thinking_delta",
            "contentIndex": 1,
            "delta": "hmm",
            "partial": partial,
        }
    )
    thinking["redacted"] = True
    recorder.send(
        {
            "type": "thinking_end",
            "contentIndex": 1,
            "content": "hmm",
            "partial": partial,
        }
    )
    recorder.send({"type": "done", "reason": "stop", "message": partial})

    assert [frame["type"] for frame in recorder.frames] == [
        "start",
        "text_start",
        "text_delta",
        "text_delta",
        "text_end",
        "thinking_start",
        "thinking_delta",
        "thinking_end",
    ]
    restored = reduce_assistant_message_frames(recorder.frames)
    assert restored["content"] == [
        {"type": "text", "text": "Hello", "textSignature": "sig-1"},
        {"type": "thinking", "thinking": "hmm", "redacted": True},
    ]
    # The start frame carries a snapshot, not the live accumulator.
    assert recorder.frames[0]["partial"]["content"] == []


def test_tool_call_frames_round_trip() -> None:
    partial = _message()
    recorder = _Recorder()
    recorder.send({"type": "start", "partial": partial})
    tool_call: Any = {
        "type": "toolCall",
        "id": "call-1",
        "name": "get",
        "arguments": {},
    }
    partial["content"].append(tool_call)
    recorder.send({"type": "toolcall_start", "contentIndex": 0, "partial": partial})
    for delta in ('{"city":', ' "SF"}'):
        recorder.send(
            {
                "type": "toolcall_delta",
                "contentIndex": 0,
                "delta": delta,
                "partial": partial,
            }
        )
    tool_call["arguments"] = {"city": "SF"}
    recorder.send(
        {
            "type": "toolcall_end",
            "contentIndex": 0,
            "toolCall": dict(tool_call),
            "partial": partial,
        }
    )
    recorder.send({"type": "done", "reason": "toolUse", "message": partial})

    assert [frame["type"] for frame in recorder.frames] == [
        "start",
        "toolcall_start",
        "toolcall_delta",
        "toolcall_delta",
        "toolcall_end",
    ]
    restored = reduce_assistant_message_frames(recorder.frames)
    assert restored["content"] == [
        {"type": "toolCall", "id": "call-1", "name": "get", "arguments": {"city": "SF"}}
    ]


def test_unfinished_tool_call_arguments_are_parsed_from_json() -> None:
    frames = [
        {"type": "start", "partial": _message()},
        {
            "type": "toolcall_start",
            "contentIndex": 0,
            "toolCall": {"type": "toolCall", "id": "c", "name": "n", "arguments": {}},
        },
        {"type": "toolcall_delta", "contentIndex": 0, "delta": '{"a": 1'},
    ]
    restored = reduce_assistant_message_frames(frames)
    assert restored["content"][0]["arguments"] == {"a": 1}


def test_encoder_rejects_misordered_events() -> None:
    encoder = AssistantMessageFrameEncoder()
    with pytest.raises(RuntimeError, match="appears before start"):
        encoder.encode(
            {
                "type": "text_delta",
                "contentIndex": 0,
                "delta": "x",
                "partial": _message(),
            }
        )

    encoder = AssistantMessageFrameEncoder()
    partial = _message()
    encoder.encode({"type": "start", "partial": partial})
    with pytest.raises(RuntimeError, match="more than one start event"):
        encoder.encode({"type": "start", "partial": partial})
    encoder.encode({"type": "done", "reason": "stop", "message": partial})
    with pytest.raises(RuntimeError, match="follows a terminal event"):
        encoder.encode({"type": "error", "reason": "error", "error": partial})


def test_reducer_requires_start_first() -> None:
    with pytest.raises(RuntimeError, match="appears before the start frame"):
        reduce_assistant_message_frames(
            [
                {"type": "text_delta", "contentIndex": 0, "delta": "x"},
                {"type": "start", "partial": _message()},
            ]
        )
    assert reduce_assistant_message_frames([]) is None

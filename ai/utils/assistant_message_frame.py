"""assistant 消息的增量帧构建。"""

import copy
import json
from collections.abc import Iterable
from typing import Any, Literal, NotRequired, TypedDict, cast

from ..types import (
    AssistantMessage,
    AssistantMessageEvent,
    TextContent,
    ThinkingContent,
    ToolCall,
)
from .json_parse import parse_streaming_json


class FrameStart(TypedDict):
    type: Literal["start"]
    partial: AssistantMessage


class FrameTextStart(TypedDict):
    type: Literal["text_start"]
    contentIndex: int
    content: TextContent


class FrameTextDelta(TypedDict):
    type: Literal["text_delta"]
    contentIndex: int
    delta: str


class FrameTextEnd(TypedDict):
    type: Literal["text_end"]
    contentIndex: int
    content: str
    textSignature: NotRequired[str]


class FrameThinkingStart(TypedDict):
    type: Literal["thinking_start"]
    contentIndex: int
    content: ThinkingContent


class FrameThinkingDelta(TypedDict):
    type: Literal["thinking_delta"]
    contentIndex: int
    delta: str


class FrameThinkingEnd(TypedDict):
    type: Literal["thinking_end"]
    contentIndex: int
    content: str
    thinkingSignature: NotRequired[str]
    redacted: NotRequired[bool]


class FrameToolCallStart(TypedDict):
    type: Literal["toolcall_start"]
    contentIndex: int
    toolCall: ToolCall


class FrameToolCallCheckpoint(TypedDict):
    type: Literal["toolcall_checkpoint"]
    contentIndex: int
    json: str


class FrameToolCallDelta(TypedDict):
    type: Literal["toolcall_delta"]
    contentIndex: int
    delta: str


class FrameToolCallEnd(TypedDict):
    type: Literal["toolcall_end"]
    contentIndex: int
    id: str
    name: str
    arguments: dict[str, Any]
    thoughtSignature: NotRequired[str]
    namespace: NotRequired[str]


type AssistantMessageFrame = (
    FrameStart
    | FrameTextStart
    | FrameTextDelta
    | FrameTextEnd
    | FrameThinkingStart
    | FrameThinkingDelta
    | FrameThinkingEnd
    | FrameToolCallStart
    | FrameToolCallCheckpoint
    | FrameToolCallDelta
    | FrameToolCallEnd
)


class _TextEncoderState(TypedDict):
    kind: Literal["text", "thinking"]
    coveredChars: int
    deltaChars: int


class _ToolEncoderState(TypedDict):
    kind: Literal["toolCall"]
    caughtUp: bool
    catchupJson: str
    snapshotArguments: str


type _EncoderBlockState = _TextEncoderState | _ToolEncoderState


class _TextReducerState(TypedDict):
    kind: Literal["text", "thinking"]
    ended: bool


class _ToolReducerState(TypedDict):
    kind: Literal["toolCall"]
    ended: bool
    json: str


type _ReducerBlockState = _TextReducerState | _ToolReducerState

type _ContentFrame = (
    FrameTextStart
    | FrameTextDelta
    | FrameTextEnd
    | FrameThinkingStart
    | FrameThinkingDelta
    | FrameThinkingEnd
    | FrameToolCallStart
    | FrameToolCallDelta
    | FrameToolCallEnd
)


def _clone_text_content(content: TextContent) -> TextContent:
    clone: TextContent = {"type": "text", "text": content["text"]}
    if (text_signature_value := content.get("textSignature")) is not None:
        clone["textSignature"] = text_signature_value
    return clone


def _clone_thinking_content(content: ThinkingContent) -> ThinkingContent:
    clone: ThinkingContent = {"type": "thinking", "thinking": content["thinking"]}
    if (thinking_signature_value := content.get("thinkingSignature")) is not None:
        clone["thinkingSignature"] = thinking_signature_value
    if (redacted_value := content.get("redacted")) is not None:
        clone["redacted"] = redacted_value
    return clone


def _clone_tool_call(tool_call: ToolCall) -> ToolCall:
    clone: ToolCall = {
        "type": "toolCall",
        "id": tool_call["id"],
        "name": tool_call["name"],
        "arguments": copy.deepcopy(tool_call.get("arguments") or {}),
    }
    if (thought_signature_value := tool_call.get("thoughtSignature")) is not None:
        clone["thoughtSignature"] = thought_signature_value
    if (namespace_value := tool_call.get("namespace")) is not None:
        clone["namespace"] = namespace_value
    return clone


def _clone_start_message(message: AssistantMessage) -> AssistantMessage:
    clone: AssistantMessage = {
        "role": "assistant",
        "content": [],
        "api": message["api"],
        "provider": message["provider"],
        "model": message["model"],
        "usage": copy.deepcopy(message["usage"]),
        "stopReason": "pending",
        "timestamp": message["timestamp"],
    }
    for key in ("responseModel", "responseId", "providerThinkingLevel"):
        value = cast("dict[str, Any]", message).get(key)
        if value is not None:
            cast("dict[str, Any]", clone)[key] = value
    if diagnostics_value := message.get("diagnostics"):
        clone["diagnostics"] = copy.deepcopy(diagnostics_value)
    return clone


def _assert_content_index(content_index: Any) -> None:
    if (
        not isinstance(content_index, int)
        or isinstance(content_index, bool)
        or content_index < 0
    ):
        raise RuntimeError(
            f"Invalid assistant message frame contentIndex: {content_index}"
        )


def _event_block(event: Any) -> Any:
    _assert_content_index(event["contentIndex"])
    content = event["partial"]["content"]
    block = (
        content[event["contentIndex"]] if event["contentIndex"] < len(content) else None
    )
    if block is None:
        raise RuntimeError(
            f"{event['type']} event has no content block at index {event['contentIndex']}"
        )
    return block


def _serialized_arguments(arguments_value: Any) -> str:
    try:
        return json.dumps(arguments_value, separators=(",", ":"), ensure_ascii=False)
    except (TypeError, ValueError) as error:
        raise RuntimeError("Tool-call arguments are not JSON-serializable") from error


_EMPTY_PARSED_TOOL_ARGUMENTS = _serialized_arguments(parse_streaming_json(""))


def _same_value(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left is right
    return bool(left == right)


def _is_json_prefix(snapshot: Any, current: Any) -> bool:
    if isinstance(snapshot, str):
        return isinstance(current, str) and current.startswith(snapshot)
    if isinstance(snapshot, list):
        return (
            isinstance(current, list)
            and len(snapshot) <= len(current)
            and all(
                _is_json_prefix(value, current[index])
                for index, value in enumerate(snapshot)
            )
        )
    if not isinstance(snapshot, dict):
        return _same_value(snapshot, current)
    if not isinstance(current, dict):
        return False
    return all(
        key in current and _is_json_prefix(value, current[key])
        for key, value in snapshot.items()
    )


class AssistantMessageFrameEncoder:
    """Encodes one assistant stream.

    ``partial`` remains a shared live accumulator; the encoder uses per-block
    offsets to avoid replaying deltas already visible when an older queued event
    is consumed.
    """

    def __init__(self) -> None:
        self._started = False
        self._terminal = False
        self._blocks: dict[int, _EncoderBlockState] = {}

    def encode(self, event: AssistantMessageEvent) -> AssistantMessageFrame | None:
        if self._terminal:
            raise RuntimeError(
                f"Assistant message event {event['type']} follows a terminal event"
            )

        if event["type"] == "start":
            if self._started:
                raise RuntimeError(
                    "Assistant message stream contains more than one start event"
                )
            self._started = True
            return {"type": "start", "partial": _clone_start_message(event["partial"])}
        if event["type"] == "done":
            if not self._started:
                raise RuntimeError("Assistant message done event appears before start")
            self._terminal = True
            return None
        if event["type"] == "error":
            self._terminal = True
            return None

        if not self._started:
            raise RuntimeError(
                f"Assistant message {event['type']} event appears before start"
            )

        content_event = cast("_ContentFrame", event)
        if event["type"] == "text_start":
            content = _event_block(content_event)
            if content["type"] != "text":
                raise RuntimeError(
                    f"text_start event points to {content['type']} block at index "
                    f"{content_event['contentIndex']}"
                )
            self._start_block(
                content_event["contentIndex"],
                {
                    "kind": "text",
                    "coveredChars": len(content["text"]),
                    "deltaChars": 0,
                },
            )
            return {
                "type": "text_start",
                "contentIndex": content_event["contentIndex"],
                "content": _clone_text_content(content),
            }
        if event["type"] == "text_delta":
            return self._encode_text_delta(
                event["contentIndex"], event["delta"], "text"
            )
        if event["type"] == "text_end":
            content = _event_block(content_event)
            if content["type"] != "text":
                raise RuntimeError(
                    f"text_end event points to {content['type']} block at index "
                    f"{content_event['contentIndex']}"
                )
            self._end_block(content_event["contentIndex"], "text")
            frame: FrameTextEnd = {
                "type": "text_end",
                "contentIndex": content_event["contentIndex"],
                "content": event["content"],
            }
            if (text_signature_value := content.get("textSignature")) is not None:
                frame["textSignature"] = text_signature_value
            return frame
        if event["type"] == "thinking_start":
            content = _event_block(content_event)
            if content["type"] != "thinking":
                raise RuntimeError(
                    f"thinking_start event points to {content['type']} block at index "
                    f"{content_event['contentIndex']}"
                )
            self._start_block(
                content_event["contentIndex"],
                {
                    "kind": "thinking",
                    "coveredChars": len(content["thinking"]),
                    "deltaChars": 0,
                },
            )
            return {
                "type": "thinking_start",
                "contentIndex": content_event["contentIndex"],
                "content": _clone_thinking_content(content),
            }
        if event["type"] == "thinking_delta":
            return self._encode_text_delta(
                event["contentIndex"], event["delta"], "thinking"
            )
        if event["type"] == "thinking_end":
            content = _event_block(content_event)
            if content["type"] != "thinking":
                raise RuntimeError(
                    f"thinking_end event points to {content['type']} block at index "
                    f"{content_event['contentIndex']}"
                )
            self._end_block(content_event["contentIndex"], "thinking")
            thinking_frame: FrameThinkingEnd = {
                "type": "thinking_end",
                "contentIndex": content_event["contentIndex"],
                "content": event["content"],
            }
            if (
                thinking_signature_value := content.get("thinkingSignature")
            ) is not None:
                thinking_frame["thinkingSignature"] = thinking_signature_value
            if (redacted_value := content.get("redacted")) is not None:
                thinking_frame["redacted"] = redacted_value
            return thinking_frame
        if event["type"] == "toolcall_start":
            content = _event_block(content_event)
            if content["type"] != "toolCall":
                raise RuntimeError(
                    f"toolcall_start event points to {content['type']} block at index "
                    f"{content_event['contentIndex']}"
                )
            snapshot_arguments = _serialized_arguments(content.get("arguments") or {})
            caught_up = snapshot_arguments == _EMPTY_PARSED_TOOL_ARGUMENTS
            self._start_block(
                content_event["contentIndex"],
                {
                    "kind": "toolCall",
                    "caughtUp": caught_up,
                    "catchupJson": "",
                    "snapshotArguments": "" if caught_up else snapshot_arguments,
                },
            )
            return {
                "type": "toolcall_start",
                "contentIndex": content_event["contentIndex"],
                "toolCall": _clone_tool_call(content),
            }
        if event["type"] == "toolcall_delta":
            state = self._block(event["contentIndex"], "toolCall")
            if state["kind"] != "toolCall":
                raise RuntimeError("Unreachable tool-call encoder state")
            if state["caughtUp"]:
                if not event["delta"]:
                    return None
                return {
                    "type": "toolcall_delta",
                    "contentIndex": event["contentIndex"],
                    "delta": event["delta"],
                }
            state["catchupJson"] += event["delta"]
            arguments_value = parse_streaming_json(state["catchupJson"])
            if _serialized_arguments(arguments_value) != state["snapshotArguments"]:
                # Legacy grammar calls include the initial input in toolcall_start, but
                # their JSON delta stream still begins at an empty input. Its parsed
                # arguments can therefore extend, rather than reproduce, the snapshot.
                snapshot_arguments = parse_streaming_json(state["snapshotArguments"])
                if not _is_json_prefix(snapshot_arguments, arguments_value):
                    return None
            state["caughtUp"] = True
            state["snapshotArguments"] = ""
            catchup_json = state["catchupJson"]
            state["catchupJson"] = ""
            if not catchup_json:
                return None
            return {
                "type": "toolcall_checkpoint",
                "contentIndex": event["contentIndex"],
                "json": catchup_json,
            }
        if event["type"] == "toolcall_end":
            content = _event_block(content_event)
            if content["type"] != "toolCall":
                raise RuntimeError(
                    f"toolcall_end event points to {content['type']} block at index "
                    f"{content_event['contentIndex']}"
                )
            tool_call = event["toolCall"]
            if tool_call["type"] != "toolCall":
                raise RuntimeError(
                    f"toolcall_end event has invalid tool call at index "
                    f"{content_event['contentIndex']}"
                )
            self._end_block(content_event["contentIndex"], "toolCall")
            end_frame: FrameToolCallEnd = {
                "type": "toolcall_end",
                "contentIndex": content_event["contentIndex"],
                "id": tool_call["id"],
                "name": tool_call["name"],
                "arguments": copy.deepcopy(tool_call.get("arguments") or {}),
            }
            if (
                thought_signature_value := tool_call.get("thoughtSignature")
            ) is not None:
                end_frame["thoughtSignature"] = thought_signature_value
            if (namespace_value := tool_call.get("namespace")) is not None:
                end_frame["namespace"] = namespace_value
            return end_frame

        raise RuntimeError(f"Unsupported assistant message event: {event['type']}")

    def _start_block(self, content_index: int, state: _EncoderBlockState) -> None:
        _assert_content_index(content_index)
        if content_index in self._blocks:
            raise RuntimeError(
                f"Assistant message block {content_index} starts more than once"
            )
        self._blocks[content_index] = state

    def _block(self, content_index: int, kind: str) -> _EncoderBlockState:
        _assert_content_index(content_index)
        state = self._blocks.get(content_index)
        if state is None:
            raise RuntimeError(
                f"Assistant message {kind} block {content_index} has not started"
            )
        if state["kind"] != kind:
            raise RuntimeError(
                f"Assistant message block {content_index} is {state['kind']}, not {kind}"
            )
        return state

    def _end_block(self, content_index: int, kind: str) -> None:
        self._block(content_index, kind)
        del self._blocks[content_index]

    def _encode_text_delta(
        self, content_index: int, delta: str, kind: Literal["text", "thinking"]
    ) -> AssistantMessageFrame | None:
        state = self._block(content_index, kind)
        if state["kind"] == "toolCall":
            raise RuntimeError("Unreachable text encoder state")
        delta_start = state["deltaChars"]
        state["deltaChars"] += len(delta)
        covered = max(0, state["coveredChars"] - delta_start)
        if covered >= len(delta):
            return None
        uncovered = delta if covered == 0 else delta[covered:]
        if kind == "text":
            return {
                "type": "text_delta",
                "contentIndex": content_index,
                "delta": uncovered,
            }
        return {
            "type": "thinking_delta",
            "contentIndex": content_index,
            "delta": uncovered,
        }


def _append_block(
    message: AssistantMessage,
    states: dict[int, _ReducerBlockState],
    content_index: int,
    block: Any,
    state: _ReducerBlockState,
) -> None:
    _assert_content_index(content_index)
    content = message["content"]
    if content_index != len(content):
        reason = (
            "already exists" if content_index < len(content) else "would leave a gap"
        )
        raise RuntimeError(
            f"Cannot start assistant message block at index {content_index}: {reason}"
        )
    content.append(copy.deepcopy(block))
    states[content_index] = state


def _active_block(
    message: AssistantMessage,
    states: dict[int, _ReducerBlockState],
    content_index: int,
    expected_kind: str,
    frame_type: str,
) -> tuple[Any, _ReducerBlockState]:
    _assert_content_index(content_index)
    state = states.get(content_index)
    content = message["content"]
    block = content[content_index] if content_index < len(content) else None
    if state is None or block is None:
        raise RuntimeError(
            f"{frame_type} frame has no started block at index {content_index}"
        )
    if state["kind"] != expected_kind or block["type"] != expected_kind:
        raise RuntimeError(
            f"{frame_type} frame expected {expected_kind} block at index {content_index}, "
            f"found {block['type']}"
        )
    if state["ended"]:
        raise RuntimeError(
            f"{frame_type} frame follows the end of block at index {content_index}"
        )
    return block, state


def reduce_assistant_message_frames(
    frames: Iterable[AssistantMessageFrame],
) -> AssistantMessage | None:
    """Replay compact frames without mutating them.

    Returns None when the iterable contains no start frame.
    """
    message: AssistantMessage | None = None
    frame_before_start: str | None = None
    states: dict[int, _ReducerBlockState] = {}

    for frame in frames:
        if frame["type"] == "start":
            if message is not None:
                raise RuntimeError(
                    "Assistant message frame sequence contains more than one start frame"
                )
            if frame_before_start is not None:
                raise RuntimeError(
                    f"{frame_before_start} frame appears before the start frame"
                )
            message = copy.deepcopy(frame["partial"])
            continue
        if message is None:
            if frame_before_start is None:
                frame_before_start = frame["type"]
            continue

        if frame["type"] == "text_start":
            if frame["content"]["type"] != "text":
                raise RuntimeError(
                    f"text_start frame contains {frame['content']['type']} content"
                )
            _append_block(
                message,
                states,
                frame["contentIndex"],
                frame["content"],
                {"kind": "text", "ended": False},
            )
        elif frame["type"] == "text_delta":
            block, _state = _active_block(
                message, states, frame["contentIndex"], "text", frame["type"]
            )
            if block["type"] != "text":
                raise RuntimeError("Unreachable text frame state")
            block["text"] += frame["delta"]
        elif frame["type"] == "text_end":
            block, state = _active_block(
                message, states, frame["contentIndex"], "text", frame["type"]
            )
            if block["type"] != "text":
                raise RuntimeError("Unreachable text frame state")
            block["text"] = frame["content"]
            block.pop("textSignature", None)
            if (text_signature_value := frame.get("textSignature")) is not None:
                block["textSignature"] = text_signature_value
            state["ended"] = True
        elif frame["type"] == "thinking_start":
            if frame["content"]["type"] != "thinking":
                raise RuntimeError(
                    f"thinking_start frame contains {frame['content']['type']} content"
                )
            _append_block(
                message,
                states,
                frame["contentIndex"],
                frame["content"],
                {"kind": "thinking", "ended": False},
            )
        elif frame["type"] == "thinking_delta":
            block, _state = _active_block(
                message, states, frame["contentIndex"], "thinking", frame["type"]
            )
            if block["type"] != "thinking":
                raise RuntimeError("Unreachable thinking frame state")
            block["thinking"] += frame["delta"]
        elif frame["type"] == "thinking_end":
            block, state = _active_block(
                message, states, frame["contentIndex"], "thinking", frame["type"]
            )
            if block["type"] != "thinking":
                raise RuntimeError("Unreachable thinking frame state")
            block["thinking"] = frame["content"]
            block.pop("thinkingSignature", None)
            block.pop("redacted", None)
            if (thinking_signature_value := frame.get("thinkingSignature")) is not None:
                block["thinkingSignature"] = thinking_signature_value
            if (redacted_value := frame.get("redacted")) is not None:
                block["redacted"] = redacted_value
            state["ended"] = True
        elif frame["type"] == "toolcall_start":
            if frame["toolCall"]["type"] != "toolCall":
                raise RuntimeError(
                    f"toolcall_start frame contains {frame['toolCall']['type']} content"
                )
            _append_block(
                message,
                states,
                frame["contentIndex"],
                frame["toolCall"],
                {"kind": "toolCall", "ended": False, "json": ""},
            )
        elif frame["type"] == "toolcall_checkpoint":
            block, state = _active_block(
                message, states, frame["contentIndex"], "toolCall", frame["type"]
            )
            if block["type"] != "toolCall" or state["kind"] != "toolCall":
                raise RuntimeError("Unreachable tool-call checkpoint state")
            state["json"] = frame["json"]
            block["arguments"] = parse_streaming_json(frame["json"])
        elif frame["type"] == "toolcall_delta":
            block, state = _active_block(
                message, states, frame["contentIndex"], "toolCall", frame["type"]
            )
            if block["type"] != "toolCall" or state["kind"] != "toolCall":
                raise RuntimeError("Unreachable tool-call frame state")
            state["json"] += frame["delta"]
        elif frame["type"] == "toolcall_end":
            block, state = _active_block(
                message, states, frame["contentIndex"], "toolCall", frame["type"]
            )
            if block["type"] != "toolCall":
                raise RuntimeError("Unreachable tool-call frame state")
            block["id"] = frame["id"]
            block["name"] = frame["name"]
            block["arguments"] = copy.deepcopy(frame["arguments"])
            block.pop("thoughtSignature", None)
            block.pop("namespace", None)
            if (thought_signature_value := frame.get("thoughtSignature")) is not None:
                block["thoughtSignature"] = thought_signature_value
            if (namespace_value := frame.get("namespace")) is not None:
                block["namespace"] = namespace_value
            state["ended"] = True

    if message is None:
        return None
    for content_index, state in states.items():
        if state["kind"] != "toolCall" or state["ended"] or not state["json"]:
            continue
        block = message["content"][content_index]
        if block["type"] != "toolCall":
            raise RuntimeError("Unreachable tool-call frame state")
        block["arguments"] = parse_streaming_json(state["json"])

    return message

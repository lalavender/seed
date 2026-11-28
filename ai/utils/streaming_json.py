"""流式 JSON 解析。"""

import re
from dataclasses import dataclass
from typing import Any, Literal

from ..types import JsonObject, JsonValue
from .json_parse import parse_tool_call_arguments

# Where a value sits in its parent; None for a value in an invalid position.
Slot = dict[
    str, Any
]  # {"kind": "root"} | {"kind": "member", "key": str} | {"kind": "element", "index": int}

# A path from the root value: member keys and array indices.
type JsonPath = tuple[str | int, ...]


@dataclass
class _SetChange:
    kind: Literal["set"]
    path: JsonPath
    value: JsonValue


@dataclass
class _AppendChange:
    kind: Literal["append"]
    path: JsonPath
    text: str


type JsonChange = _SetChange | _AppendChange
type OpenChange = _SetChange | _AppendChange


@dataclass
class _Frame:
    container: JsonObject | list[JsonValue]
    slot: Slot | None
    # Where the container sits, when its changes are reported.
    path: JsonPath | None
    # Whether changes inside it are reported; when not, its whole value is
    # reported as it closes.
    reports_inside: bool
    # Members or elements; what a copy of the container costs.
    size: int = 0
    # Objects: the key read last, where the member value goes.
    key: str | None = None
    phase: Literal["key", "colon", "value", "comma"] = "key"


@dataclass
class _OpenString:
    target: Literal["key", "value"]
    slot: Slot | None
    text: str = ""
    # Escape read so far: "" for none, otherwise a backslash and up to five more characters.
    escape: str = ""
    # Where a value string sits, when its changes are reported.
    path: JsonPath | None = None
    # The change this string extends, while it is the newest change of the piece.
    change: OpenChange | None = None


# Changes are reported at most this deep, so a path costs O(1) to build.
MAX_REPORTED_DEPTH = 32

ROOT_SLOT: Slot = {"kind": "root"}
# Copy credit per append and per appended character. The floor keeps small
# documents fresh at every snapshot.
CREDIT_PER_APPEND = 256
CREDIT_PER_CHARACTER = 8
# An unterminated number longer than this is not shown until it ends, so
# ``snapshot()`` stays cheap.
MAX_PENDING_SCALAR_LENGTH = 64
NUMBER = re.compile(r"^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?$")
INTEGER = re.compile(r"^-?(?:0|[1-9]\d*)$")
NUMBER_WITHOUT_EXPONENT_DIGITS = re.compile(r"^(-?(?:0|[1-9]\d*)(?:\.\d+)?)[eE][+-]?$")
LITERALS: tuple[tuple[str, JsonValue], ...] = (
    ("true", True),
    ("false", False),
    ("null", None),
)

QUOTE = '"'
BACKSLASH = "\\"

SIMPLE_ESCAPES: dict[str, str] = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}

DELIMITERS = frozenset(' \t\n\r,:{}[]"')


class StreamingJsonParser:
    """Incremental, tolerant JSON parser; see the module docstring for its rules and costs."""

    def __init__(self) -> None:
        self._root: JsonValue | None = None
        self._done = False
        self._stack: list[_Frame] = []
        self._string: _OpenString | None = None
        self._scalar = ""
        self._scalar_slot: Slot | None = None
        # Sum of ``size + 1`` over the open path: what a fresh snapshot copies.
        self._path_cost = 0
        self._credit = 0
        self._dirty = False
        self._snapshot: JsonValue | None = None
        self._changes: list[OpenChange] = []

    # -- public API ---------------------------------------------------------

    def append(self, text: str) -> list[JsonChange]:
        """Read the next piece of text; returns the changes it made, in order."""
        self._credit += CREDIT_PER_APPEND + CREDIT_PER_CHARACTER * len(text)
        self._changes = []
        if self._string is not None:
            self._string.change = None
        index = 0
        while index < len(text) and not self._done:
            open_ = self._string
            if open_ is not None:
                index = self._read_string(open_, text, index)
            elif self._scalar:
                index = self._read_scalar(text, index)
            else:
                self._structural(text[index])
                index += 1
        return list(self._changes)

    def snapshot(self) -> JsonValue | None:
        """The value of the text read so far.

        ``None`` before a value starts, otherwise a plain JSON value that never
        changes afterwards. Returns the previous snapshot while a fresh copy of
        the open path is not yet paid for (see the module docstring).
        """
        if not self._dirty:
            return self._snapshot
        pending = self._pending_scalar()
        cost = self._path_cost + (0 if pending is None else 1)
        if cost > self._credit:
            return self._snapshot
        self._credit -= cost
        self._dirty = False
        self._snapshot = self._copy_open_path(pending)
        return self._snapshot

    # -- string reading -----------------------------------------------------

    def _read_string(self, open_: _OpenString, text: str, start: int) -> int:
        run_start = start
        index = start
        while index < len(text):
            char = text[index]
            if open_.escape:
                if self._continue_escape(open_, char):
                    run_start = index + 1
                    index += 1
                    continue
                # Not part of the escape: read it as a normal string character below.
                run_start = index
            if char == QUOTE:
                if index > run_start:
                    self._append_string(open_, text[run_start:index])
                self._end_string(open_)
                return index + 1
            if char == BACKSLASH:
                if index > run_start:
                    self._append_string(open_, text[run_start:index])
                open_.escape = "\\"
                run_start = index + 1
            index += 1
        if len(text) > run_start:
            self._append_string(open_, text[run_start:])
        return len(text)

    def _read_scalar(self, text: str, start: int) -> int:
        end = start
        while end < len(text) and text[end] not in DELIMITERS:
            end += 1
        if end > start:
            self._scalar += text[start:end]
            if self._scalar_slot is not None:
                self._dirty = True
        if end < len(text):
            self._end_scalar()
        return end

    # -- structural reading -------------------------------------------------

    def _structural(self, char: str) -> None:
        if char in " \t\n\r":
            return
        if char == '"':
            self._start_string()
            return
        if char in "{[":
            self._open_container({} if char == "{" else [])
            return
        if char in "}]":
            self._close_container()
            return
        if char == ":":
            frame = self._stack[-1] if self._stack else None
            if (
                frame is not None
                and isinstance(frame.container, dict)
                and frame.phase == "colon"
            ):
                frame.phase = "value"
            return
        if char == ",":
            frame = self._stack[-1] if self._stack else None
            if frame is not None:
                frame.phase = "value" if isinstance(frame.container, list) else "key"
            return
        self._scalar = char
        self._scalar_slot = self._value_slot()
        if self._scalar_slot is not None:
            self._dirty = True

    def _value_slot(self) -> Slot | None:
        frame = self._stack[-1] if self._stack else None
        if frame is None:
            return None if self._root is not None else ROOT_SLOT
        if isinstance(frame.container, list):
            return {"kind": "element", "index": len(frame.container)}
        # A missing colon is tolerated: ``{"a" 1}`` reads as ``{"a": 1}``.
        if frame.phase in ("value", "colon") and frame.key is not None:
            return {"kind": "member", "key": frame.key}
        return None

    def _start_string(self) -> None:
        frame = self._stack[-1] if self._stack else None
        # A missing comma is tolerated: ``{"a": 1 "b": 2}`` reads the second member.
        if (
            frame is not None
            and isinstance(frame.container, dict)
            and frame.phase in ("key", "comma")
        ):
            self._string = _OpenString(target="key", slot=None)
            return
        slot = self._value_slot()
        path = self._reported_path(slot)
        self._string = _OpenString(target="value", slot=slot, path=path)
        self._place(slot, "")
        if path is not None:
            self._string.change = self._report(_SetChange("set", path, ""))

    def _reported_path(self, slot: Slot | None) -> JsonPath | None:
        if slot is None:
            return None
        if slot["kind"] == "root":
            return ()
        frame = self._stack[-1]
        if not frame.reports_inside:
            return None
        assert frame.path is not None
        return (*frame.path, slot["key"] if slot["kind"] == "member" else slot["index"])

    def _report(self, change: OpenChange) -> OpenChange:
        self._changes.append(change)
        return change

    def _continue_escape(self, open_: _OpenString, char: str) -> bool:
        """Continue an escape with ``char``; False when ``char`` must be read normally."""
        if open_.escape == "\\":
            decoded = SIMPLE_ESCAPES.get(char)
            if decoded is not None:
                open_.escape = ""
                self._append_string(open_, decoded)
                return True
            if char == "u":
                open_.escape = "\\u"
                return True
            # Invalid escape: keep the backslash as text, as repairJson() does.
            open_.escape = ""
            self._append_string(open_, "\\")
            return False
        if _is_hex_digit(char):
            open_.escape += char
            if len(open_.escape) < 6:
                return True
            decoded = chr(int(open_.escape[2:], 16))  # noqa: FURB166 - \u prefix stripped
            open_.escape = ""
            self._append_string(open_, decoded)
            return True
        # ``\u`` without four hex digits: keep it as text.
        literal = open_.escape
        open_.escape = ""
        self._append_string(open_, literal)
        return False

    def _append_string(self, open_: _OpenString, text: str) -> None:
        open_.text += text
        if open_.target != "value":
            return
        self._place(open_.slot, open_.text)
        if open_.path is None:
            return
        # Extend this string's newest change while nothing came after it.
        change = open_.change
        if change is not None and self._changes and self._changes[-1] is change:
            if isinstance(change, _SetChange):
                change.value = f"{change.value}{text}"
            else:
                change.text += text
            return
        open_.change = self._report(_AppendChange("append", open_.path, text))

    def _end_string(self, open_: _OpenString) -> None:
        self._string = None
        frame = self._stack[-1] if self._stack else None
        if open_.target == "key":
            if frame is None:
                return
            frame.key = open_.text
            frame.phase = "colon"
            return
        self._value_ended(frame)

    def _end_scalar(self) -> None:
        token = self._scalar
        slot = self._scalar_slot
        self._scalar = ""
        self._scalar_slot = None
        value = _scalar_value(token)
        if value is not _UNSET:
            self._place(slot, value)
            path = self._reported_path(slot)
            if path is not None:
                self._report(_SetChange("set", path, value))
        self._value_ended(self._stack[-1] if self._stack else None)

    def _pending_scalar(self) -> tuple[Slot, JsonValue] | None:
        slot = self._scalar_slot
        token = self._scalar
        if slot is None or not token or len(token) > MAX_PENDING_SCALAR_LENGTH:
            return None
        pending = _pending_scalar_value(token)
        return None if pending is _UNSET else (slot, pending)

    def _open_container(self, container: JsonObject | list[JsonValue]) -> None:
        slot = self._value_slot()
        path = self._reported_path(slot)
        self._place(slot, container)
        self._stack.append(
            _Frame(
                container=container,
                slot=slot,
                path=path,
                reports_inside=path is not None and len(path) < MAX_REPORTED_DEPTH,
                phase="value" if isinstance(container, list) else "key",
            )
        )
        self._path_cost += 1
        self._dirty = True
        # A fresh container: the working one keeps changing, and a change never does.
        if path is not None:
            self._report(
                _SetChange("set", path, [] if isinstance(container, list) else {})
            )

    def _close_container(self) -> None:
        if not self._stack:
            # A stray closer outside any container is ignored.
            return
        frame = self._stack.pop()
        self._path_cost -= frame.size + 1
        self._dirty = True
        # Too deep to report inside: the whole value, final now that it is closed.
        if frame.path is not None and not frame.reports_inside:
            self._report(_SetChange("set", frame.path, frame.container))
        self._value_ended(self._stack[-1] if self._stack else None)

    def _value_ended(self, frame: _Frame | None) -> None:
        if frame is None:
            # Text after the root value is ignored, but only once a root value exists.
            if self._root is not None:
                self._done = True
            return
        frame.phase = "comma"

    def _place(self, slot: Slot | None, value: JsonValue) -> None:
        """Set the value at ``slot`` in the open path; nothing for an invalid position."""
        if slot is None:
            return
        self._dirty = True
        if slot["kind"] == "root":
            self._root = value
            return
        frame = self._stack[-1]
        if slot["kind"] == "element":
            elements = frame.container
            assert isinstance(elements, list)
            if slot["index"] == len(elements):
                frame.size += 1
                self._path_cost += 1
                elements.append(value)
            else:
                elements[slot["index"]] = value
            return
        members = frame.container
        assert isinstance(members, dict)
        if slot["key"] not in members:
            frame.size += 1
            self._path_cost += 1
        # Python dicts have no prototype, so ``__proto__`` is an ordinary member.
        members[slot["key"]] = value

    def _copy_open_path(
        self, pending: tuple[Slot, JsonValue] | None
    ) -> JsonValue | None:
        """A fresh snapshot: copies of the open containers, innermost first."""
        if not self._stack:
            if pending is not None and pending[0]["kind"] == "root":
                return pending[1]
            return self._root
        child: JsonValue | None = None
        child_slot: Slot | None = None
        for depth in range(len(self._stack) - 1, -1, -1):
            frame = self._stack[depth]
            copy: JsonObject | list[JsonValue]
            if isinstance(frame.container, list):
                copy = list(frame.container)
            else:
                copy = dict(frame.container)
            if depth == len(self._stack) - 1 and pending is not None:
                _set_slot(copy, pending[0], pending[1])
            if child is not None and child_slot is not None:
                _set_slot(copy, child_slot, child)
            child = copy
            child_slot = frame.slot
        # The outermost open container is the root unless it sits in an invalid position.
        return (
            child
            if child_slot is not None and child_slot["kind"] == "root"
            else self._root
        )


class ToolCallArgumentsStream:
    """The arguments of one streaming tool call.

    Keeps the raw text for the one full parse when the call ends, plus a
    :class:`StreamingJsonParser` for the partial arguments in between.
    """

    def __init__(self) -> None:
        self._text = ""
        self._parser = StreamingJsonParser()
        self._snapshot: JsonValue | None = None
        self._arguments: JsonObject = {}

    @property
    def text(self) -> str:
        """The raw argument text received so far."""
        return self._text

    def append(self, delta: str) -> JsonObject:
        """Append a piece of argument text; returns the partial arguments, a new object whenever they changed."""
        self._text += delta
        self._parser.append(delta)
        return self._partial()

    def replace(self, text: str) -> dict[str, Any]:
        """Take the provider's complete argument text.

        When it continues the text so far, returns the missing piece as ``delta``;
        otherwise starts over with ``text``. Either way returns the partial
        arguments of ``text``.
        """
        if text.startswith(self._text):
            delta = text[len(self._text) :]
            return {
                "delta": delta,
                "arguments": self._partial() if delta == "" else self.append(delta),
            }
        self._text = ""
        self._parser = StreamingJsonParser()
        return {"arguments": self.append(text)}

    def finish(self) -> dict[str, Any]:
        """The final arguments: one full parse of the complete text, which reports malformed arguments."""
        return parse_tool_call_arguments(self._text)

    def _partial(self) -> JsonObject:
        snapshot = self._parser.snapshot()
        if snapshot is self._snapshot:
            return self._arguments
        self._snapshot = snapshot
        # Tool arguments are an object; any other partial value shows as no arguments yet.
        self._arguments = snapshot if isinstance(snapshot, dict) else {}
        return self._arguments


_UNSET = object()


def _is_hex_digit(char: str) -> bool:
    return "0" <= char <= "9" or "a" <= char <= "f" or "A" <= char <= "F"


def _number(token: str) -> float | int:
    return int(token) if INTEGER.match(token) else float(token)


def _scalar_value(token: str) -> JsonValue:
    """The value of a complete number or literal token; ``_UNSET`` for anything else."""
    for literal, value in LITERALS:
        if token == literal:
            return value
    return _number(token) if NUMBER.match(token) else _UNSET  # type: ignore[return-value]


def _pending_scalar_value(token: str) -> Any:
    """The value an unterminated number or literal token shows; ``_UNSET`` when it shows nothing."""
    for literal, value in LITERALS:
        if literal.startswith(token):
            return value
    if NUMBER.match(token):
        return _number(token)
    mantissa = NUMBER_WITHOUT_EXPONENT_DIGITS.match(token)
    return _UNSET if mantissa is None else _number(mantissa.group(1))


def _set_slot(
    container: JsonObject | list[JsonValue], slot: Slot, value: JsonValue
) -> None:
    if slot["kind"] == "element":
        assert isinstance(container, list)
        index = slot["index"]
        if index < len(container):
            container[index] = value
        else:
            container.append(value)
    elif slot["kind"] == "member":
        assert isinstance(container, dict)
        container[slot["key"]] = value

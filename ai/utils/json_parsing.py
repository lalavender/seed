"""JSON 修复、流式解析与工具调用参数解析."""

import json
import re
from dataclasses import dataclass
from typing import Any, Literal, cast

from ..types import JsonObject, JsonValue

VALID_JSON_ESCAPES = frozenset(['"', "\\", "/", "b", "f", "n", "r", "t"])
_UNICODE_ESCAPE = re.compile(r"^[0-9a-fA-F]{4}$")


def repair_json(json_text: str) -> str:
    """修复格式错误的 JSON 字符串字面量.

    转义字符串中的原始控制字符，并在无效转义字符前把反斜杠加倍。
    """
    repaired: list[str] = []
    in_string = False
    index = 0
    length = len(json_text)
    while index < length:
        char = json_text[index]

        if not in_string:
            repaired.append(char)
            if char == '"':
                in_string = True
            index += 1
            continue

        if char == '"':
            repaired.append(char)
            in_string = False
            index += 1
            continue

        if char == "\\":
            next_char = json_text[index + 1] if index + 1 < length else None
            if next_char is None:
                repaired.append("\\\\")
                index += 1
                continue

            if next_char == "u":
                unicode_digits = json_text[index + 2 : index + 6]
                if _UNICODE_ESCAPE.match(unicode_digits):
                    repaired.append(f"\\u{unicode_digits}")
                    index += 6
                    continue

            if next_char in VALID_JSON_ESCAPES:
                repaired.append(f"\\{next_char}")
                index += 2
                continue

            repaired.append("\\\\")
            index += 1
            continue

        # 控制字符必须转义；``json.dumps`` 的单字符输出即为转义序列。
        repaired.append(json.dumps(char)[1:-1] if char < " " else char)
        index += 1

    return "".join(repaired)


def _reject_constant(name: str) -> Any:
    """JS ``JSON.parse`` 拒绝 ``NaN``/``Infinity``；Python 默认接受它们."""
    raise ValueError(f"Unexpected token {name} in JSON")


def _parse(json_text: str) -> Any:
    return json.loads(json_text, parse_constant=_reject_constant)


def parse_json_with_repair(json_text: str) -> Any:
    """解析 JSON；首次解析失败时修复格式错误的字符串字面量."""
    try:
        return _parse(json_text)
    except ValueError:
        repaired_json = repair_json(json_text)
        if repaired_json != json_text:
            return _parse(repaired_json)
        raise


def parse_tool_call_arguments(json_text: str | None) -> dict[str, Any]:
    """解析已完成工具调用的完整参数文本.

    绝不保留部分解析的前缀：不是合法 JSON 对象的文本表示模型发送了格式错误的参数。此时 ``arguments`` 为 ``{}``，``argumentsError`` 描述问题，包括模型发送的文本。
    """
    if not json_text or not json_text.strip():
        return {"arguments": {}}
    try:
        parsed = parse_json_with_repair(json_text)
        if not isinstance(parsed, dict):
            raise TypeError("Tool arguments must be a JSON object")
        return {"arguments": parsed}
    except Exception as error:  # noqa: BLE001 - 报告给模型
        return {
            "arguments": {},
            "argumentsError": f"{error}\n\nReceived arguments:\n{json_text}",
        }


def parse_streaming_json(partial_json: str | None) -> Any:
    """解析流式过程中可能不完整的 JSON；总是返回值.

    对不完整情况使用本模块容错的 :class:`StreamingJsonParser`（上游使用 ``partial-json`` 包）。
    """
    if not partial_json or not partial_json.strip():
        return {}

    try:
        return _parse(partial_json)
    except ValueError:
        pass
    try:
        return parse_json_with_repair(partial_json)
    except ValueError:
        pass

    parser = StreamingJsonParser()
    parser.append(partial_json)
    snapshot = parser.snapshot()
    return {} if snapshot is None else snapshot


# 值在父级中的位置；无效位置为 None。
Slot = dict[
    str, Any
]  # 位置类型：{"kind": "root"} | {"kind": "member", "key": str} | {"kind": "element", "index": int}

# 从根值开始的路径：member key 和数组索引。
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
    # 容器所在位置（当其变化被报告时）。
    path: JsonPath | None
    # 是否报告其中的变化；不报告时，整个值在关闭时
    # 一次性报告。
    reports_inside: bool
    # 成员或元素；容器副本的成本。
    size: int = 0
    # 对象：最后读取的 key，成员值放在这里。
    key: str | None = None
    phase: Literal["key", "colon", "value", "comma"] = "key"


@dataclass
class _OpenString:
    target: Literal["key", "value"]
    slot: Slot | None
    text: str = ""
    # 目前读取的转义：无则为 ""，否则是反斜杠加最多五个字符。
    escape: str = ""
    # 值字符串所在位置（当其变化被报告时）。
    path: JsonPath | None = None
    # 此字符串扩展的变化，当它是该片段最新的变化时。
    change: OpenChange | None = None


# 变化最多报告到这个深度，因此构建路径的成本为 O(1)。
MAX_REPORTED_DEPTH = 32

ROOT_SLOT: Slot = {"kind": "root"}
# 每次 append 和每个追加字符的复制额度。下限让小型
# 文档在每次快照时保持新鲜。
CREDIT_PER_APPEND = 256
CREDIT_PER_CHARACTER = 8
# 未终止的数字超过此长度时不显示，直到结束，从而
# 让 ``snapshot()`` 保持低成本。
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
HEX_DIGITS = "0123456789abcdefABCDEF"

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
    """增量、容错的 JSON 解析器；规则和成本见模块 docstring."""

    def __init__(self) -> None:
        self._root: JsonValue | None = None
        self._done = False
        self._stack: list[_Frame] = []
        self._string: _OpenString | None = None
        self._scalar = ""
        self._scalar_slot: Slot | None = None
        # 打开路径上 ``size + 1`` 的总和：全新快照复制的内容。
        self._path_cost = 0
        self._credit = 0
        self._dirty = False
        self._snapshot: JsonValue | None = None
        self._changes: list[OpenChange] = []

    # -- 公开 API ---------------------------------------------------------

    def append(self, text: str) -> list[JsonChange]:
        """读取下一段文本；按顺序返回其造成的变化."""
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
        """目前读取文本的值.

        值开始前为 ``None``，否则为之后不再变化的普通 JSON 值。当打开路径的新副本尚未支付成本时返回上一个快照（见模块 docstring）。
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

    # -- 字符串读取 -------------------------------------------------------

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
                # 不属于转义：下面按普通字符串字符读取。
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

    # -- 结构读取 ---------------------------------------------------------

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
        # 容忍缺失冒号：``{"a" 1}`` 读作 ``{"a": 1}``。
        if frame.phase in ("value", "colon") and frame.key is not None:
            return {"kind": "member", "key": frame.key}
        return None

    def _start_string(self) -> None:
        frame = self._stack[-1] if self._stack else None
        # 容忍缺失逗号：``{"a": 1 "b": 2}`` 读取第二个成员。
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
        """用 ``char`` 继续转义；当 ``char`` 必须按普通字符读取时返回 False."""
        if open_.escape == "\\":
            decoded = SIMPLE_ESCAPES.get(char)
            if decoded is not None:
                open_.escape = ""
                self._append_string(open_, decoded)
                return True
            if char == "u":
                open_.escape = "\\u"
                return True
            # 无效转义：像 repairJson() 一样把反斜杠保留为文本。
            open_.escape = ""
            self._append_string(open_, "\\")
            return False
        if char in HEX_DIGITS:
            open_.escape += char
            if len(open_.escape) < 6:
                return True
            decoded = chr(int(open_.escape[2:], 16))  # noqa: FURB166 - 去掉 \u 前缀
            open_.escape = ""
            self._append_string(open_, decoded)
            return True
        # 没有四位十六进制的 ``\u``：保留为文本。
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
        # 当其后没有新变化时，扩展此字符串最新的变化。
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
        # 全新的容器：工作容器会持续变化，而变化对象不会。
        if path is not None:
            self._report(
                _SetChange("set", path, [] if isinstance(container, list) else {})
            )

    def _close_container(self) -> None:
        if not self._stack:
            # 任何容器外的杂散关闭符会被忽略。
            return
        frame = self._stack.pop()
        self._path_cost -= frame.size + 1
        self._dirty = True
        # 太深而无法在内部报告：整个值，关闭后即为最终值。
        if frame.path is not None and not frame.reports_inside:
            self._report(_SetChange("set", frame.path, frame.container))
        self._value_ended(self._stack[-1] if self._stack else None)

    def _value_ended(self, frame: _Frame | None) -> None:
        if frame is None:
            # 根值之后的文本会被忽略，但仅在根值已存在后。
            if self._root is not None:
                self._done = True
            return
        frame.phase = "comma"

    def _place(self, slot: Slot | None, value: JsonValue) -> None:
        """把值放到打开路径中的 ``slot``；无效位置不操作."""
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
        # Python dict 没有 prototype，因此 ``__proto__`` 是普通成员。
        members[slot["key"]] = value

    def _copy_open_path(
        self, pending: tuple[Slot, JsonValue] | None
    ) -> JsonValue | None:
        """全新快照：打开容器的副本，最内层在前."""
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
        # 最外层的打开容器是根，除非它位于无效位置。
        return (
            child
            if child_slot is not None and child_slot["kind"] == "root"
            else self._root
        )


class ToolCallArgumentsStream:
    """一次流式工具调用的参数.

    保留原始文本，用于调用结束时的一次完整解析，并保留 :class:`StreamingJsonParser` 处理中间的部分参数。
    """

    def __init__(self) -> None:
        self._text = ""
        self._parser = StreamingJsonParser()
        self._snapshot: JsonValue | None = None
        self._arguments: JsonObject = {}

    @property
    def text(self) -> str:
        """目前收到的原始参数文本."""
        return self._text

    def append(self, delta: str) -> JsonObject:
        """追加一段参数文本；返回部分参数，变化时返回新对象."""
        self._text += delta
        self._parser.append(delta)
        return self._partial()

    def replace(self, text: str) -> dict[str, Any]:
        """接收 provider 的完整参数文本.

        当它接续目前文本时，返回缺失部分作为 ``delta``；否则用 ``text`` 重新开始。两种方式都返回 ``text`` 的部分参数。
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
        """最终参数：对完整文本做一次完整解析，会报告格式错误的参数."""
        return parse_tool_call_arguments(self._text)

    def _partial(self) -> JsonObject:
        snapshot = self._parser.snapshot()
        if snapshot is self._snapshot:
            return self._arguments
        self._snapshot = snapshot
        # 工具参数是对象；任何其他部分值暂时显示为无参数。
        self._arguments = snapshot if isinstance(snapshot, dict) else {}
        return self._arguments


_UNSET = object()


def _number(token: str) -> float | int:
    return int(token) if INTEGER.match(token) else float(token)


def _scalar_value(token: str) -> JsonValue:
    """完整数字或字面量 token 的值；其他情况为 ``_UNSET``."""
    for literal, value in LITERALS:
        if token == literal:
            return value
    # 哨兵不是 JSON 值，调用方只做身份比较。
    return _number(token) if NUMBER.match(token) else cast("JsonValue", _UNSET)


def _pending_scalar_value(token: str) -> Any:
    """未终止数字或字面量 token 显示的值；不显示任何内容时为 ``_UNSET``."""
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

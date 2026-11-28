"""JSON 修复与流式解析辅助函数。"""

import json
import re
from typing import Any

from ..types import JsonObject

VALID_JSON_ESCAPES = frozenset(['"', "\\", "/", "b", "f", "n", "r", "t"])
_UNICODE_ESCAPE = re.compile(r"^[0-9a-fA-F]{4}$")


def is_control_character(char: str) -> bool:
    code_point = ord(char)
    return 0x00 <= code_point <= 0x1F


def escape_control_character(char: str) -> str:
    swap = {"\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}
    return swap.get(char) or f"\\u{ord(char):04x}"


def repair_json(json_text: str) -> str:
    """Repair malformed JSON string literals.

    Escapes raw control characters inside strings and doubles backslashes before
    invalid escape characters.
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

        repaired.append(
            escape_control_character(char) if is_control_character(char) else char
        )
        index += 1

    return "".join(repaired)


def _reject_constant(name: str) -> Any:
    """JS ``JSON.parse`` rejects ``NaN``/``Infinity``; Python accepts them by default."""
    raise ValueError(f"Unexpected token {name} in JSON")


def _parse(json_text: str) -> Any:
    return json.loads(json_text, parse_constant=_reject_constant)


def parse_json_with_repair(json_text: str) -> Any:
    """Parse JSON, repairing malformed string literals when the first parse fails."""
    try:
        return _parse(json_text)
    except ValueError:
        repaired_json = repair_json(json_text)
        if repaired_json != json_text:
            return _parse(repaired_json)
        raise


def parse_tool_call_arguments(json_text: str | None) -> dict[str, Any]:
    """Parse the model's complete arguments text of a finished tool call.

    Never keeps a partially parsed prefix: text that is not a valid JSON object
    means the model sent malformed arguments. ``arguments`` is then ``{}`` and
    ``argumentsError`` describes the problem, including the text the model sent.
    """
    if not json_text or not json_text.strip():
        return {"arguments": {}}
    try:
        parsed = parse_json_with_repair(json_text)
        if not isinstance(parsed, dict):
            raise TypeError("Tool arguments must be a JSON object")
        return {"arguments": parsed}
    except Exception as error:  # noqa: BLE001 - reported to the model
        return {
            "arguments": {},
            "argumentsError": f"{error}\n\nReceived arguments:\n{json_text}",
        }


def parse_streaming_json(partial_json: str | None) -> Any:
    """Parse potentially incomplete JSON during streaming; always returns a value.

    Uses the tolerant :class:`ai.utils.streaming_json.StreamingJsonParser` for the
    incomplete case (upstream uses the ``partial-json`` package).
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

    # 延迟导入：streaming_json 会导入本模块。
    from .streaming_json import StreamingJsonParser

    parser = StreamingJsonParser()
    parser.append(partial_json)
    snapshot = parser.snapshot()
    return {} if snapshot is None else snapshot


def tool_arguments(value: Any) -> JsonObject:
    """Narrow a partial value to tool-call arguments (an object)."""
    return value if isinstance(value, dict) else {}

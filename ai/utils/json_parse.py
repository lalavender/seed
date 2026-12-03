"""JSON 修复与流式解析辅助函数。"""

import json
import re
from typing import Any

VALID_JSON_ESCAPES = frozenset(['"', "\\", "/", "b", "f", "n", "r", "t"])
_UNICODE_ESCAPE = re.compile(r"^[0-9a-fA-F]{4}$")


def repair_json(json_text: str) -> str:
    """修复格式错误的 JSON 字符串字面量。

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
    """JS ``JSON.parse`` 拒绝 ``NaN``/``Infinity``；Python 默认接受它们。"""
    raise ValueError(f"Unexpected token {name} in JSON")


def _parse(json_text: str) -> Any:
    return json.loads(json_text, parse_constant=_reject_constant)


def parse_json_with_repair(json_text: str) -> Any:
    """解析 JSON；首次解析失败时修复格式错误的字符串字面量。"""
    try:
        return _parse(json_text)
    except ValueError:
        repaired_json = repair_json(json_text)
        if repaired_json != json_text:
            return _parse(repaired_json)
        raise


def parse_tool_call_arguments(json_text: str | None) -> dict[str, Any]:
    """解析已完成工具调用的完整参数文本。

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
    """解析流式过程中可能不完整的 JSON；总是返回值。

    对不完整情况使用容错的 :class:`ai.utils.streaming_json.StreamingJsonParser`（上游使用 ``partial-json`` 包）。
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

"""解析高亮代码中的 HTML 实体。"""

from dataclasses import dataclass

_NAMED_ENTITIES = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'"}


@dataclass(frozen=True, slots=True)
class DecodedHtmlEntity:
    """解码后的文本及其在源字符串中占用的长度。"""

    text: str
    length: int


def _decode_code_point(code_point: int) -> str | None:
    if code_point < 0 or code_point > 0x10FFFF:
        return None
    return chr(code_point)


def decode_html_entity(entity: str) -> str | None:
    """解码 ``&name;``、``&#N;`` 或 ``&#xN;`` 形式的实体；无法识别时返回 ``None``。"""
    named = _NAMED_ENTITIES.get(entity)
    if named is not None:
        return named

    if entity.startswith(("#x", "#X")):
        try:
            return _decode_code_point(int(entity, 0))
        except ValueError:
            return None

    if entity.startswith("#"):
        try:
            return _decode_code_point(int(entity[1:], 10))
        except ValueError:
            return None

    return None


def decode_html_entity_at(html: str, index: int) -> DecodedHtmlEntity | None:
    """从 ``html[index] == "&"`` 处尝试解码一个实体。"""
    semicolon_index = html.find(";", index + 1)
    if semicolon_index == -1 or semicolon_index - index > 16:
        return None

    entity = html[index + 1 : semicolon_index]
    decoded = decode_html_entity(entity)
    if decoded is None:
        return None

    return DecodedHtmlEntity(text=decoded, length=semicolon_index - index + 1)

"""模型元数据和 provider 配置的 schema builder。

Schema 是普通 JSON Schema 对象（``dict[str, Any]``）：可用 ``json.dumps`` 序列化，并可用任意 JSON Schema 校验器校验。会遮蔽 Python 内置名称的 builder 带尾随下划线（``str_``、``int_``、``bool_``、``tuple_``、``map_``）。
"""

from collections.abc import Mapping
from typing import Any, Final, NotRequired, TypedDict

type Schema = dict[str, Any]


class Annotations(TypedDict, total=False):
    """每个 builder 都接受的注解：它们描述 schema，从不改变其接受范围。"""

    title: str
    description: str
    examples: list[Any]
    deprecated: bool
    # 默认值，供工具和表单使用的注解；校验永远不会插入它。
    default: Any


class OptionalProperty[T]:
    """:func:`obj` 的可选属性；``{"name": opt(str_())}`` 可以省略 ``name``。"""

    __slots__ = ("schema",)

    def __init__(self, schema: T) -> None:
        self.schema = schema


def opt[S: Schema](schema: S) -> OptionalProperty[S]:
    """把 ``obj()`` 属性标记为可选。"""
    return OptionalProperty(schema)


type Property = Schema | OptionalProperty[Schema]
type Properties = Mapping[str, Property]


def _merge(schema: Schema, options: Mapping[str, Any] | None) -> Schema:
    if options:
        schema.update(options)
    return schema


def str_(options: Mapping[str, Any] | None = None, **keywords: Any) -> Schema:
    """字符串，可带长度边界（按码点）、pattern 和 format。"""
    return _merge({"type": "string"}, {**(options or {}), **keywords})


def num(options: Mapping[str, Any] | None = None, **keywords: Any) -> Schema:
    """有可选边界的数字。"""
    return _merge({"type": "number"}, {**(options or {}), **keywords})


def int_(options: Mapping[str, Any] | None = None, **keywords: Any) -> Schema:
    """有可选边界的整数。"""
    return _merge({"type": "integer"}, {**(options or {}), **keywords})


def bool_(options: Mapping[str, Any] | None = None, **keywords: Any) -> Schema:
    """布尔值。"""
    return _merge({"type": "boolean"}, {**(options or {}), **keywords})


def nul(options: Mapping[str, Any] | None = None) -> Schema:
    """空值 ``null``。"""
    return _merge({"type": "null"}, options)


def unknown(options: Mapping[str, Any] | None = None) -> Schema:
    """任意值。"""
    return dict(options or {})


def lit(value: str | float | bool | None, options: Annotations | None = None) -> Schema:
    """精确等于 ``value``（字符串、数字、布尔值或 null）。"""
    return _merge({"const": value}, options)


def one_of(
    values: list[str] | tuple[str, ...] | list[int], options: Annotations | None = None
) -> Schema:
    """给定值之一。"""
    return _merge({"enum": list(values)}, options)


def union(schemas: list[Schema], options: Mapping[str, Any] | None = None) -> Schema:
    """给定 schema 之一。"""
    return _merge({"anyOf": schemas}, options)


def nullable(schema: Schema, options: Mapping[str, Any] | None = None) -> Schema:
    """``schema`` 或 ``null``。"""
    return _merge({"anyOf": [schema, {"type": "null"}]}, options)


def arr(
    items: Schema, options: Mapping[str, Any] | None = None, **keywords: Any
) -> Schema:
    """``items`` 数组，可带长度边界和唯一性要求。"""
    return _merge({"type": "array", "items": items}, {**(options or {}), **keywords})


def tuple_(items: list[Schema], options: Mapping[str, Any] | None = None) -> Schema:
    """固定长度数组，其项按顺序匹配 ``items``。"""
    return _merge(
        {"type": "array", "prefixItems": items, "items": False, "minItems": len(items)},
        options,
    )


def map_(value: Schema, options: Mapping[str, Any] | None = None) -> Schema:
    """字符串键、``value`` 值的对象（record）。"""
    return _merge({"type": "object", "additionalProperties": value}, options)


def unsafe[T](schema: Schema | None = None) -> dict[str, Any]:
    """把 ``schema`` 类型标注为接受 ``T``，用于 builder 无法表达的值。"""
    return schema if schema is not None else {}


def recursive[T](id: str, build: Any) -> Schema:
    """包含自身的 schema；``id`` 成为 schema 的 ``$id`` 和 ``$ref`` 目标。"""
    schema: Schema = build({"$ref": id})
    schema["$id"] = id
    return schema


def obj(
    properties: Mapping[str, Property],
    options: Mapping[str, Any] | None = None,
    *,
    open: bool = False,
) -> Schema:
    """封闭对象：给定属性（除非用 ``opt()``，否则必填）且不允许其他属性。"""
    props: dict[str, Schema] = {}
    required: list[str] = []
    for name, property in properties.items():
        if isinstance(property, OptionalProperty):
            props[name] = property.schema
        else:
            props[name] = property
            required.append(name)
    schema: Schema = {"type": "object", "properties": props}
    if required:
        schema["required"] = required
    if not open:
        schema["additionalProperties"] = False
    return _merge(schema, options)


# ---------------------------------------------------------------------------
# 配置 schema 的 builder
# ---------------------------------------------------------------------------


def open_object(
    properties: Properties, options: Mapping[str, Any] | None = None
) -> Schema:
    """允许其他属性的对象；``additionalProperties: true`` 显式说明这一点。"""
    annotations = dict(options or {})
    additional_properties = annotations.pop("additionalProperties", None)
    schema = obj(properties, annotations, open=True)
    return {**schema, "additionalProperties": True} if additional_properties else schema


def string_literal(value: str, options: Mapping[str, Any] | None = None) -> Schema:
    """单个字符串：``{"type": "string", "const": value}``。"""
    return _merge({"type": "string", "const": value}, options)


def string_record(value: Schema, options: Mapping[str, Any] | None = None) -> Schema:
    """任意字符串键、``value`` 值的对象。"""
    return _merge({"type": "object", "patternProperties": {"^.*$": value}}, options)


__all__ = [
    "Annotations",
    "OptionalProperty",
    "Properties",
    "Property",
    "Schema",
    "arr",
    "bool_",
    "int_",
    "lit",
    "map_",
    "nul",
    "nullable",
    "num",
    "obj",
    "one_of",
    "open_object",
    "opt",
    "recursive",
    "str_",
    "string_literal",
    "string_record",
    "tuple_",
    "union",
    "unknown",
    "unsafe",
]

_ = (Final, NotRequired)

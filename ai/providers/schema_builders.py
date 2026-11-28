"""Schema builders for model metadata and provider configuration.

Schemas are plain JSON Schema objects (``dict[str, Any]``): they serialize with
``json.dumps`` and validate with any JSON Schema validator. Names that would
shadow Python builtins get a trailing underscore (``str_``, ``int_``,
``bool_``, ``tuple_``, ``map_``).
"""

from collections.abc import Mapping
from typing import Any, Final, NotRequired, TypedDict

type Schema = dict[str, Any]


class Annotations(TypedDict, total=False):
    """Annotations every builder accepts: they describe the schema and never change what it accepts."""

    title: str
    description: str
    examples: list[Any]
    deprecated: bool
    # A default value, an annotation for tools and forms; validation never inserts it.
    default: Any


class OptionalProperty[T]:
    """An optional property of :func:`obj`; ``{"name": opt(str_())}`` may omit ``name``."""

    __slots__ = ("schema",)

    def __init__(self, schema: T) -> None:
        self.schema = schema


def opt[S: Schema](schema: S) -> OptionalProperty[S]:
    """Mark an ``obj()`` property as optional."""
    return OptionalProperty(schema)


type Property = Schema | OptionalProperty[Schema]
type Properties = Mapping[str, Property]


def _merge(schema: Schema, options: Mapping[str, Any] | None) -> Schema:
    if options:
        schema.update(options)
    return schema


def str_(options: Mapping[str, Any] | None = None, **keywords: Any) -> Schema:
    """A string, with optional length bounds (in code points), pattern and format."""
    return _merge({"type": "string"}, {**(options or {}), **keywords})


def num(options: Mapping[str, Any] | None = None, **keywords: Any) -> Schema:
    """A number within optional bounds."""
    return _merge({"type": "number"}, {**(options or {}), **keywords})


def int_(options: Mapping[str, Any] | None = None, **keywords: Any) -> Schema:
    """An integer within optional bounds."""
    return _merge({"type": "integer"}, {**(options or {}), **keywords})


def bool_(options: Mapping[str, Any] | None = None, **keywords: Any) -> Schema:
    """A boolean."""
    return _merge({"type": "boolean"}, {**(options or {}), **keywords})


def nul(options: Mapping[str, Any] | None = None) -> Schema:
    """``null``."""
    return _merge({"type": "null"}, options)


def unknown(options: Mapping[str, Any] | None = None) -> Schema:
    """Any value."""
    return dict(options or {})


def lit(value: str | float | bool | None, options: Annotations | None = None) -> Schema:
    """Exactly ``value`` (a string, number, boolean or null)."""
    return _merge({"const": value}, options)


def one_of(
    values: list[str] | tuple[str, ...] | list[int], options: Annotations | None = None
) -> Schema:
    """One of the given values."""
    return _merge({"enum": list(values)}, options)


def union(schemas: list[Schema], options: Mapping[str, Any] | None = None) -> Schema:
    """Any of the given schemas."""
    return _merge({"anyOf": schemas}, options)


def nullable(schema: Schema, options: Mapping[str, Any] | None = None) -> Schema:
    """``schema`` or ``null``."""
    return _merge({"anyOf": [schema, {"type": "null"}]}, options)


def arr(
    items: Schema, options: Mapping[str, Any] | None = None, **keywords: Any
) -> Schema:
    """An array of ``items``, with optional length bounds and unique items."""
    return _merge({"type": "array", "items": items}, {**(options or {}), **keywords})


def tuple_(items: list[Schema], options: Mapping[str, Any] | None = None) -> Schema:
    """A fixed-length array whose items match ``items`` in order."""
    return _merge(
        {"type": "array", "prefixItems": items, "items": False, "minItems": len(items)},
        options,
    )


def map_(value: Schema, options: Mapping[str, Any] | None = None) -> Schema:
    """An object with string keys and values of ``value`` (a record)."""
    return _merge({"type": "object", "additionalProperties": value}, options)


def unsafe[T](schema: Schema | None = None) -> dict[str, Any]:
    """``schema`` typed as accepting ``T``, for values the builders cannot express."""
    return schema if schema is not None else {}


def recursive[T](id: str, build: Any) -> Schema:
    """A schema that contains itself; ``id`` becomes the schema's ``$id`` and ``$ref`` target."""
    schema: Schema = build({"$ref": id})
    schema["$id"] = id
    return schema


def obj(
    properties: Mapping[str, Property],
    options: Mapping[str, Any] | None = None,
    *,
    open: bool = False,
) -> Schema:
    """A closed object: the given properties (required unless ``opt()``) and no others."""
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
# Builders for the configuration schemas
# ---------------------------------------------------------------------------


def open_object(
    properties: Properties, options: Mapping[str, Any] | None = None
) -> Schema:
    """An object that allows other properties; ``additionalProperties: true`` says so explicitly."""
    annotations = dict(options or {})
    additional_properties = annotations.pop("additionalProperties", None)
    schema = obj(properties, annotations, open=True)
    return {**schema, "additionalProperties": True} if additional_properties else schema


def string_literal(value: str, options: Mapping[str, Any] | None = None) -> Schema:
    """One string: ``{"type": "string", "const": value}``."""
    return _merge({"type": "string", "const": value}, options)


def string_record(value: Schema, options: Mapping[str, Any] | None = None) -> Schema:
    """An object with any string keys and values of ``value``."""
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

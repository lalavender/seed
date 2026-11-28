"""参数校验辅助函数。"""

import json
import re
from collections.abc import Iterator, Sequence
from typing import Any, cast

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError, ValidationError

from ..types import Tool, ToolCall

# One compiled validator per schema object: tool schemas are long-lived. The
# upstream WeakMap is emulated by keying on the schema's ``id`` and holding a
# reference, so an entry lives exactly as long as its schema.
_validator_cache: dict[int, tuple[dict[str, Any], Draft202012Validator]] = {}
_OMIT = object()


def get_validator(schema: dict[str, Any]) -> Draft202012Validator:
    cached = _validator_cache.get(id(schema))
    if cached is not None and cached[0] is schema:
        return cached[1]
    # A schema that cannot be compiled fails at the call, like pi-schema's compile.
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as error:
        raise ValueError(str(error)) from error
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    _validator_cache[id(schema)] = (schema, validator)
    return validator


def format_validation_path(path: Sequence[str | int] | str) -> str:
    """A JSON Pointer (or an error path) as the dotted path the model sees.

    ``/edits/0/oldText`` -> ``edits.0.oldText``.
    """
    if isinstance(path, str):
        if path == "":
            return "root"
        segments: Iterator[str] = (
            segment.replace("~1", "/").replace("~0", "~")
            for segment in path[1:].split("/")
        )
    else:
        segments = (str(segment) for segment in path)
    text = ".".join(segments)
    return text or "root"


def validate_tool_call(tools: Sequence[Tool], tool_call: ToolCall) -> Any:
    """Find a tool by name and validate the tool call arguments against its JSON Schema."""
    tool = next(
        (candidate for candidate in tools if candidate["name"] == tool_call["name"]),
        None,
    )
    if tool is None:
        raise ValueError(f'Tool "{tool_call["name"]}" not found')
    return validate_tool_arguments(tool, tool_call)


def validate_tool_arguments(tool: Tool, tool_call: ToolCall) -> Any:
    """Validate (and coerce) tool call arguments against the tool's JSON Schema.

    Raises ``ValueError`` with a formatted message when validation fails.
    """
    if arguments_error := tool_call.get("argumentsError"):
        raise ValueError(
            f'Invalid arguments for tool "{tool_call["name"]}": {arguments_error}'
        )

    schema = cast("dict[str, Any]", tool["parameters"])
    validator = get_validator(schema)
    # A copy, so tools that modify their arguments never modify the tool call in the transcript.
    arguments = json.loads(json.dumps(tool_call["arguments"]))
    coerced = _coerce(schema, arguments, schema, set())

    errors = _validate(validator, coerced, schema)
    if not errors:
        return coerced

    formatted = "\n".join(f"  - {path}: {message}" for path, message in errors)
    raise ValueError(
        f'Validation failed for tool "{tool_call["name"]}":\n{formatted}\n\n'
        f"Received arguments:\n{json.dumps(tool_call['arguments'], indent=2)}"
    )


def _validate(
    validator: Draft202012Validator, value: Any, schema: dict[str, Any]
) -> list[tuple[str, str]]:
    """Formatted ``(path, message)`` pairs; a dangling ``$ref`` rejects only values at its place."""
    dangling = list(_dangling_ref_paths(schema, schema))
    if dangling:
        return [(path, "Unresolvable $ref") for path in dangling]

    try:
        raw_errors = list(validator.iter_errors(value))
    except Exception as raw_failure:  # noqa: BLE001 - unresolvable $ref and compile-time failures
        return [("root", str(raw_failure))]

    errors: list[tuple[str, str]] = []
    for raw_error in raw_errors:
        errors.extend(_format_error(raw_error))
    return errors


def _format_error(error: ValidationError) -> list[tuple[str, str]]:
    base_path = format_validation_path(list(error.absolute_path))
    instance = error.instance
    schema = error.schema if isinstance(error.schema, dict) else {}

    if error.validator == "required" and isinstance(instance, dict):
        required_names = cast("list[str]", error.validator_value)
        missing = [name for name in required_names if name not in instance]
        return [
            (
                format_validation_path([*error.absolute_path, name]),
                "Required property is missing",
            )
            for name in missing
        ] or [(base_path, error.message)]

    if (
        error.validator == "additionalProperties"
        and error.validator_value is False
        and isinstance(instance, dict)
    ):
        properties: dict[str, Any] = (
            cast("dict[str, Any]", schema["properties"])
            if isinstance(schema.get("properties"), dict)
            else {}
        )
        patterns: dict[str, Any] = (
            cast("dict[str, Any]", schema["patternProperties"])
            if isinstance(schema.get("patternProperties"), dict)
            else {}
        )
        extras = [
            key
            for key in instance
            if key not in properties
            and not any(re.search(pattern, key) for pattern in patterns)
        ]
        if extras:
            return [
                (
                    format_validation_path([*error.absolute_path, key]),
                    "Unexpected property",
                )
                for key in extras
            ]

    return [(base_path, error.message)]


# ---------------------------------------------------------------------------
# Coercion
# ---------------------------------------------------------------------------


def _accepts(schema: dict[str, Any], value: Any) -> bool:
    try:
        return bool(get_validator(schema).is_valid(value))
    except Exception:  # noqa: BLE001 - a schema that cannot be compiled does not accept
        return False


def _resolve_ref(root: Any, ref: str) -> Any:
    if not ref.startswith("#"):
        return None
    target = root
    for raw_segment in ref[1:].split("/")[1:] if ref != "#" else []:
        segment = raw_segment.replace("~1", "/").replace("~0", "~")
        if isinstance(target, dict) and segment in target:
            target = target[segment]
        elif (
            isinstance(target, list)
            and segment.isdigit()
            and int(segment) < len(target)
        ):
            target = target[int(segment)]
        else:
            return None
    return target


def _dangling_ref_paths(
    schema: Any, root: Any, path: tuple[str | int, ...] = ()
) -> Iterator[str]:
    if isinstance(schema, dict):
        ref = schema.get("$ref")
        if isinstance(ref, str) and _resolve_ref(root, ref) is None:
            yield format_validation_path(list(path))
        for key, value in schema.items():
            if key == "$ref":
                continue
            if key in (
                "properties",
                "patternProperties",
                "$defs",
                "definitions",
            ) and isinstance(value, dict):
                for name, child in value.items():
                    yield from _dangling_ref_paths(child, root, (*path, name))
            elif key in ("items", "additionalProperties", "not") and isinstance(
                value, dict
            ):
                yield from _dangling_ref_paths(value, root, path)
            elif key in ("prefixItems", "anyOf", "oneOf", "allOf") and isinstance(
                value, list
            ):
                for index, child in enumerate(value):
                    yield from _dangling_ref_paths(child, root, (*path, index))
    elif isinstance(schema, list):
        for index, child in enumerate(schema):
            yield from _dangling_ref_paths(child, root, (*path, index))


def _coerce(schema: Any, value: Any, root: Any, entered: set[tuple[int, int]]) -> Any:
    if not isinstance(schema, dict):
        return value

    ref = schema.get("$ref")
    if isinstance(ref, str):
        target = _resolve_ref(root, ref)
        if isinstance(target, dict):
            siblings = {key: item for key, item in schema.items() if key != "$ref"}
            value = _coerce(target, value, root, entered)
            return _coerce(siblings, value, root, entered) if siblings else value
        return value

    if _accepts(schema, value):
        return value

    # Guard against recursive schemas: (schema, value) pairs already being converted.
    key = (id(schema), id(value))
    if key in entered:
        return value
    entered = entered | {key}

    for keyword in ("anyOf", "oneOf"):
        branches = schema.get(keyword)
        if isinstance(branches, list):
            for branch in branches:
                converted = _coerce(branch, value, root, entered)
                if _accepts(branch, converted):
                    return converted
            return value

    types = schema.get("type")
    type_list = [types] if isinstance(types, str) else list(types or [])

    # A single value becomes a one-item array.
    if "array" in type_list and not isinstance(value, list) and value is not None:
        value = [value]

    converted_scalar = _convert_scalar(type_list, value)
    if converted_scalar is not _OMIT:
        value = converted_scalar

    if isinstance(value, dict) and (not type_list or "object" in type_list):
        return _coerce_object(schema, value, root, entered)

    if isinstance(value, list) and (not type_list or "array" in type_list):
        prefix_items = schema.get("prefixItems")
        items = schema.get("items")
        if isinstance(prefix_items, list) or isinstance(items, dict):
            return [
                _coerce(_item_schema(index, prefix_items, items), item, root, entered)
                for index, item in enumerate(value)
            ]

    return value


def _coerce_object(
    schema: dict[str, Any],
    value: dict[str, Any],
    root: Any,
    entered: set[tuple[int, int]],
) -> dict[str, Any]:
    properties: dict[str, Any] = (
        cast("dict[str, Any]", schema["properties"])
        if isinstance(schema.get("properties"), dict)
        else {}
    )
    patterns: dict[str, Any] = (
        cast("dict[str, Any]", schema["patternProperties"])
        if isinstance(schema.get("patternProperties"), dict)
        else {}
    )
    additional = schema.get("additionalProperties")
    required = set(schema.get("required") or [])

    result = dict(value)
    for name in list(result):
        property_schema = properties.get(name)
        if property_schema is not None:
            if (
                result[name] is None
                and name not in required
                and not _accepts(property_schema, None)
            ):
                # Pass 1: a null in an optional property is dropped, as if omitted.
                del result[name]
                continue
            result[name] = _coerce(property_schema, result[name], root, entered)
            continue

        for pattern, pattern_schema in patterns.items():
            if re.search(pattern, name):
                result[name] = _coerce(pattern_schema, result[name], root, entered)
                break
        else:
            if isinstance(additional, dict):
                result[name] = _coerce(additional, result[name], root, entered)
    return result


def _item_schema(index: int, prefix_items: Any, items: Any) -> Any:
    if isinstance(prefix_items, list):
        if index < len(prefix_items):
            return prefix_items[index]
        return items if isinstance(items, dict) else {}
    return items if isinstance(items, dict) else {}


def _convert_scalar(types: list[str], value: Any) -> Any:
    """Ajv-style primitive coercion by ``type``; ``_OMIT`` when the value stays as it is."""
    if not types:
        return _OMIT

    if "boolean" in types:
        if isinstance(value, str) and value == "true":
            return True
        if isinstance(value, str) and value == "false":
            return False
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and value in (0, 1)
        ):
            return bool(value)

    if "integer" in types and isinstance(value, str):
        try:
            return int(float(value))
        except ValueError:
            pass

    if "number" in types and isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            pass
        else:
            return (
                int(number)
                if number.is_integer() and "." not in value and "e" not in value.lower()
                else number
            )

    if "string" in types:
        if value is None:
            return "null"
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            return str(value)

    if "null" in types and value == "" and isinstance(value, str):
        return None

    if "array" in types and not isinstance(value, list):
        return [value]

    return _OMIT

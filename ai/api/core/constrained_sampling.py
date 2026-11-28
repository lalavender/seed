"""受限采样与语法约束辅助函数。"""

import copy
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, TypedDict, cast

from ...types import Tool

type UnsupportedStrictSchemaKeywordCheck = Callable[[str, Any], bool]

UNSUPPORTED_STRICT_SCHEMA_KEYS = (
    "$ref",
    "$defs",
    "definitions",
    "allOf",
    "oneOf",
    "patternProperties",
    "dependentSchemas",
    "dependencies",
    "unevaluatedProperties",
    "propertyNames",
    "contains",
    "prefixItems",
    "not",
    "if",
    "then",
    "else",
)


class UnsupportedStrictJsonSchemaError(Exception):
    """The schema is outside the strict JSON-schema subset a provider accepts."""


def _json(value: Any) -> str:
    """``JSON.stringify``: compact, UTF-8 literal."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _json_string_content(value: str) -> str:
    """``JSON.stringify(value).slice(1, -1)``: a JSON string literal without its quotes."""
    return _json(value)[1:-1]


def is_json_schema_object(value: Any) -> bool:
    return isinstance(value, dict)


def is_structured_schema(schema: Any) -> bool:
    if not is_json_schema_object(schema):
        return False
    raw_type = schema.get("type")
    types = (
        [raw_type]
        if isinstance(raw_type, str)
        else raw_type
        if isinstance(raw_type, list)
        else []
    )
    return (
        "object" in types
        or "array" in types
        or schema.get("properties") is not None
        or schema.get("items") is not None
    )


def schema_allows_null(schema: Any) -> bool:
    if not is_json_schema_object(schema):
        return False
    raw_type = schema.get("type")
    if raw_type == "null" or (isinstance(raw_type, list) and "null" in raw_type):
        return True
    if schema.get("const", object()) is None:
        return True
    enum = schema.get("enum")
    if isinstance(enum, list) and None in enum:
        return True
    any_of = schema.get("anyOf")
    return isinstance(any_of, list) and any(
        schema_allows_null(variant) for variant in any_of
    )


def make_json_schema_node_strict(
    schema: Any,
    is_unsupported_keyword: UnsupportedStrictSchemaKeywordCheck | None = None,
) -> None:
    """Convert one schema node in place to the strict subset (OpenAI strict mode)."""
    if not is_json_schema_object(schema):
        raise UnsupportedStrictJsonSchemaError("boolean schemas are unsupported")
    for key in UNSUPPORTED_STRICT_SCHEMA_KEYS:
        if schema.get(key) is not None:
            raise UnsupportedStrictJsonSchemaError(f"{key} schemas are unsupported")
    if is_unsupported_keyword is not None:
        for key, value in schema.items():
            if is_unsupported_keyword(key, value):
                raise UnsupportedStrictJsonSchemaError(
                    f"{key}: {_json(value)} is unsupported"
                )

    # OpenAI strict mode rejects nodes without a type; a bare enum counts as typed,
    # a bare const does not.
    if (
        schema.get("type") is None
        and schema.get("anyOf") is None
        and schema.get("enum") is None
    ):
        raise UnsupportedStrictJsonSchemaError("schemas without a type are unsupported")

    any_of = schema.get("anyOf")
    if any_of is not None:
        if not isinstance(any_of, list) or not any_of:
            raise UnsupportedStrictJsonSchemaError(
                "anyOf must contain at least one schema"
            )
        for variant in any_of:
            if is_structured_schema(variant):
                raise UnsupportedStrictJsonSchemaError(
                    "object and array unions are unsupported"
                )
            make_json_schema_node_strict(variant, is_unsupported_keyword)

    items = schema.get("items")
    if items is not None:
        if isinstance(items, list):
            raise UnsupportedStrictJsonSchemaError("tuple schemas are unsupported")
        make_json_schema_node_strict(items, is_unsupported_keyword)

    is_object_schema = schema.get("type") == "object"
    if schema.get("properties") is not None and not is_object_schema:
        raise UnsupportedStrictJsonSchemaError("properties require type object")
    if not is_object_schema:
        return
    if (
        schema.get("additionalProperties") is not None
        and schema.get("additionalProperties") is not False
    ):
        raise UnsupportedStrictJsonSchemaError(
            "schema-valued or true additionalProperties is unsupported"
        )
    if schema.get("properties") is not None and not is_json_schema_object(
        schema["properties"]
    ):
        raise UnsupportedStrictJsonSchemaError("object properties must be a schema map")
    required = schema.get("required")
    if required is not None and (
        not isinstance(required, list)
        or any(not isinstance(key, str) for key in required)
    ):
        raise UnsupportedStrictJsonSchemaError("object required must be a string array")

    properties: dict[str, Any] = schema.get("properties") or {}
    property_names = list(properties)
    required_set = set(required) if isinstance(required, list) else set()
    if any(key not in property_names for key in required_set):
        raise UnsupportedStrictJsonSchemaError("required contains an unknown property")
    for key, property_ in properties.items():
        make_json_schema_node_strict(property_, is_unsupported_keyword)
        if key not in required_set and not schema_allows_null(property_):
            properties[key] = {"anyOf": [property_, {"type": "null"}]}
    schema["required"] = property_names
    schema["additionalProperties"] = False


def make_strict_json_schema(
    schema: Any,
    is_unsupported_keyword: UnsupportedStrictSchemaKeywordCheck | None = None,
) -> dict[str, Any]:
    """Convert a tool schema to the strict subset expected by provider constrained sampling."""
    cloned = copy.deepcopy(schema)
    if not is_json_schema_object(cloned):
        raise UnsupportedStrictJsonSchemaError("root schema must have type object")
    make_json_schema_node_strict(cloned, is_unsupported_keyword)
    if cloned.get("type") != "object":
        raise UnsupportedStrictJsonSchemaError("root schema must have type object")
    return cast("dict[str, Any]", cloned)


def prefers_json_schema_strict_sampling(tool: Tool) -> bool:
    """Whether a tool asks for strict sampling only when possible (``strict: "prefer"``)."""
    config = tool.get("constrainedSampling")
    return bool(
        isinstance(config, dict)
        and config.get("type") == "json_schema"
        and config.get("strict") == "prefer"
    )


def get_json_schema_tool_parameters(tool: Tool, strict: bool | None) -> Any:
    parameters = tool["parameters"]
    return make_strict_json_schema(parameters) if strict is True else parameters


class GrammarConstrainedSampling(TypedDict):
    format: Literal["lark", "regex"]
    definition: str
    inputProperty: str


@dataclass
class GrammarToolInputJsonBuffer:
    """Streaming state for a grammar tool call's single string input property."""

    input: str = ""
    started: bool = False
    closed: bool = False


def get_grammar_tool_input(
    tool_name: str, arguments_: Mapping[str, Any], input_property: str
) -> str:
    input = arguments_.get(input_property)
    if not isinstance(input, str):
        raise RuntimeError(  # noqa: TRY004 - matches the upstream message contract
            f'Grammar tool call "{tool_name}" requires argument "{input_property}" to be a string.'
        )
    return input


def append_grammar_tool_input_json_delta(
    buffer: GrammarToolInputJsonBuffer, input_property: str, input_delta: str
) -> str | None:
    """Append ``inputDelta`` to a streaming grammar tool input; returns the matching JSON text piece.

    Costs time linear in the delta, never in the input so far.
    """
    if buffer.closed:
        raise RuntimeError(
            f'grammar tool input for property "{input_property}" changed after it was closed'
        )
    if not input_delta:
        return None
    buffer.input += input_delta
    return grammar_tool_input_json_start(buffer, input_property) + _json_string_content(
        input_delta
    )


def close_grammar_tool_input_json(
    buffer: GrammarToolInputJsonBuffer, input_property: str, final_input: str | None
) -> str | None:
    """Close a streaming grammar tool input; returns the rest of its JSON arguments text.

    ``finalInput`` is the complete input when the provider sends one; it must
    continue the input streamed so far. Closing again with the same input returns
    None.
    """
    if buffer.closed:
        if final_input is None or final_input == buffer.input:
            return None
        raise RuntimeError(
            f'grammar tool input for property "{input_property}" changed after it was closed'
        )
    if final_input is not None and not final_input.startswith(buffer.input):
        raise RuntimeError(
            f'grammar tool input for property "{input_property}" changed non-monotonically'
        )
    rest = "" if final_input is None else final_input[len(buffer.input) :]
    if final_input is not None:
        buffer.input = final_input
    buffer.closed = True
    return f'{grammar_tool_input_json_start(buffer, input_property)}{_json_string_content(rest)}"}}'


def grammar_tool_input_json_start(
    buffer: GrammarToolInputJsonBuffer, input_property: str
) -> str:
    """The opening of the JSON arguments text, once."""
    if buffer.started:
        return ""
    buffer.started = True
    return f'{{{json.dumps(input_property, ensure_ascii=False)}:"'


def infer_grammar_input_property(tool: Tool) -> str:
    schema = cast("dict[str, Any]", tool["parameters"])
    if schema.get("type") != "object":
        raise RuntimeError(
            "grammar constrained sampling requires an object parameter schema"
        )
    required = schema.get("required")
    if (
        not isinstance(required, list)
        or len(required) != 1
        or not isinstance(required[0], str)
    ):
        raise RuntimeError(
            "grammar constrained sampling requires exactly one required string property"
        )

    input_property = required[0]
    properties = cast("dict[str, Any]", schema.get("properties") or {})
    if not properties.get(input_property):
        raise RuntimeError(
            f"grammar constrained sampling requires a properties entry for {input_property}"
        )
    if properties[input_property].get("type") != "string":
        raise RuntimeError(
            f"grammar constrained sampling property {input_property} must have type string"
        )
    return input_property


def resolve_json_schema_strict_sampling(
    tool: Tool,
    supports_strict_mode: bool,
    is_unsupported_keyword: UnsupportedStrictSchemaKeywordCheck | None = None,
) -> bool | None:
    """Whether a JSON-schema tool is sent in strict mode.

    ``isUnsupportedKeyword`` lets a provider reject extra keywords its strict mode
    does not accept, so "prefer" tools fall back to non-strict.
    """
    config = tool.get("constrainedSampling")
    if not isinstance(config, dict) or config.get("type") != "json_schema":
        return None

    if supports_strict_mode:
        try:
            make_strict_json_schema(tool["parameters"], is_unsupported_keyword)
            return True
        except UnsupportedStrictJsonSchemaError as error:
            if config.get("strict") != "require":
                return None
            raise RuntimeError(
                f'Tool "{tool["name"]}" requires JSON-schema constrained sampling, but {error}.'
            ) from error
    if config.get("strict") == "require":
        raise RuntimeError(
            f'Tool "{tool["name"]}" requires JSON-schema constrained sampling, but strict tools '
            "are unsupported."
        )
    return None


def resolve_grammar_constrained_sampling(
    tool: Tool, supports_open_ai_grammar_tools: bool
) -> GrammarConstrainedSampling | None:
    config = tool.get("constrainedSampling")
    if not isinstance(config, dict) or config.get("type") != "grammar":
        return None

    if not supports_open_ai_grammar_tools:
        return None

    variants = cast("dict[str, Any]", config.get("variants") or {})
    lark_definition = variants.get("openai_lark")
    regex_definition = variants.get("openai_regex")
    has_lark_definition = isinstance(lark_definition, str) and bool(
        lark_definition.strip()
    )
    has_regex_definition = isinstance(regex_definition, str) and bool(
        regex_definition.strip()
    )
    if not has_lark_definition and not has_regex_definition:
        raise RuntimeError(
            f'Tool "{tool["name"]}" cannot use grammar constrained sampling: no supported '
            "grammar variant was provided."
        )

    try:
        grammar: GrammarConstrainedSampling = {
            "format": "lark" if has_lark_definition else "regex",
            "definition": cast("str", lark_definition)
            if has_lark_definition
            else str(regex_definition),
            "inputProperty": infer_grammar_input_property(tool),
        }
        return grammar
    except RuntimeError as error:
        raise RuntimeError(
            f'Tool "{tool["name"]}" cannot use grammar constrained sampling: {error}.'
        ) from error


def create_grammar_tool_input_properties(
    tools: list[Tool] | None, supports_open_ai_grammar_tools: bool
) -> dict[str, str]:
    properties: dict[str, str] = {}
    for tool in tools or []:
        grammar = resolve_grammar_constrained_sampling(
            tool, supports_open_ai_grammar_tools
        )
        if grammar is not None:
            properties[tool["name"]] = grammar["inputProperty"]
    return properties

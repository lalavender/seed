"""``ai.utils.validation`` 的参数校验与强制转换测试。

这里测的是信任边界：模型给的工具参数在进入工具执行前必须被校验和规范化。
``validate_tool_arguments`` 在 ``agent.agent_loop`` 每次工具调用主路径上。
"""

import json
from typing import Any

import pytest
from jsonschema.exceptions import ValidationError

from ai.types import Tool, ToolCall
from ai.utils.validation import (
    _OMIT,
    _accepts,
    _coerce,
    _convert_scalar,
    _dangling_ref_paths,
    _format_error,
    _item_schema,
    _resolve_ref,
    _validate,
    _validator_cache,
    format_validation_path,
    get_validator,
    validate_tool_arguments,
)

# 递归保护那条用例必须有硬超时：实现退化时不能把测试自己拖死。
_RECURSION_TIMEOUT_SECONDS = 30


def make_tool(parameters: dict[str, Any], name: str = "probe") -> Tool:
    """构造一个只用于校验的 ``Tool``。"""
    return {"name": name, "description": "probe tool", "parameters": parameters}


def make_call(arguments: dict[str, Any], **extra: Any) -> ToolCall:
    """构造一个 ``ToolCall``；``extra`` 用于 ``argumentsError`` 这类可选字段。"""
    return {
        "type": "toolCall",
        "id": "call-1",
        "name": "probe",
        "arguments": arguments,
        **extra,
    }


def run_validation(
    parameters: dict[str, Any], arguments: dict[str, Any], **extra: Any
) -> Any:
    """跑一遍校验并返回强制转换后的参数；失败时抛出。"""
    return validate_tool_arguments(make_tool(parameters), make_call(arguments, **extra))


class TestPathFormatting:
    """``format_validation_path`` 的点分路径转换。"""

    def test_json_pointer_is_turned_into_dotted_path(self) -> None:
        assert format_validation_path("/edits/0/oldText") == "edits.0.oldText"

    def test_empty_pointer_is_root(self) -> None:
        assert format_validation_path("") == "root"

    def test_empty_segment_sequence_is_root(self) -> None:
        assert format_validation_path([]) == "root"

    def test_pointer_escapes_are_unescaped(self) -> None:
        # JSON Pointer 的 ~1 是 "/"、~0 是 "~"；转义后按点分拼接，
        # 因此路径里的 "/" 会退化成段内容而非分隔符。
        assert format_validation_path("/a~1b/c~0d") == "a/b.c~d"

    def test_segments_are_stringified(self) -> None:
        assert format_validation_path([0, "a", 2]) == "0.a.2"


class TestSchemaCompilation:
    """``get_validator`` 的缓存与失败路径。"""

    def test_valid_schema_is_cached_by_identity(self) -> None:
        schema: dict[str, Any] = {"type": "object"}
        first = get_validator(schema)
        second = get_validator(schema)
        # 同一个 schema 对象命中缓存，拿到同一个校验器。
        assert first is second

    def test_invalid_schema_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="is not valid"):
            get_validator({"type": "not-a-type"})

    def test_cache_evicts_oldest_entry_beyond_capacity(self) -> None:
        from ai.utils.validation import (
            _MAX_VALIDATOR_CACHE_ENTRIES,
        )

        # 容量语义：超过上限时淘汰最久未使用的条目（popitem(last=False)）。
        _validator_cache.clear()
        schemas = [
            {"type": "object", "title": f"evict-{index}"}
            for index in range(_MAX_VALIDATOR_CACHE_ENTRIES + 1)
        ]
        for schema in schemas:
            get_validator(schema)
        assert len(_validator_cache) == _MAX_VALIDATOR_CACHE_ENTRIES
        # 第一个压入的条目被淘汰，最后一个仍在缓存里。
        assert id(schemas[0]) not in _validator_cache
        assert id(schemas[-1]) in _validator_cache
        _validator_cache.clear()


class TestValidationSuccess:
    """校验通过时的返回行为。"""

    def test_arguments_are_deep_copied(self) -> None:
        parameters = {"type": "object", "properties": {"a": {"type": "string"}}}
        arguments: dict[str, Any] = {"a": "value"}
        validated = run_validation(parameters, arguments)
        # 修改参数的工具不能改到对话记录里的原始 tool call。
        assert validated == {"a": "value"}
        assert validated is not arguments

    def test_scalar_string_coercion_happens(self) -> None:
        parameters = {"type": "object", "properties": {"a": {"type": "string"}}}
        validated = run_validation(parameters, {"a": 5})
        assert validated == {"a": "5"}


class TestValidationErrors:
    """错误路径：消息必须能定位到字段。"""

    def test_arguments_error_is_reported_verbatim(self) -> None:
        with pytest.raises(
            ValueError, match='Invalid arguments for tool "probe": bad json'
        ):
            run_validation({"type": "object"}, {}, argumentsError="bad json")

    def test_missing_required_property_is_named(self) -> None:
        parameters = {
            "type": "object",
            "properties": {"a": {"type": "string"}},
            "required": ["a"],
        }
        with pytest.raises(ValueError) as captured:
            run_validation(parameters, {})
        message = str(captured.value)
        assert 'Validation failed for tool "probe"' in message
        assert "  - a: Required property is missing" in message
        assert "Received arguments:\n{}" in message

    def test_unexpected_property_is_named(self) -> None:
        parameters = {
            "type": "object",
            "properties": {"a": {"type": "string"}},
            "additionalProperties": False,
        }
        with pytest.raises(ValueError) as captured:
            run_validation(parameters, {"a": "x", "zz": 1})
        assert "  - zz: Unexpected property" in str(captured.value)

    def test_pattern_property_is_not_reported_as_unexpected(self) -> None:
        parameters = {
            "type": "object",
            "patternProperties": {"^x-": {"type": "string"}},
            "additionalProperties": False,
        }
        # 命中 patternProperties 的键不算多余属性，且值被强制成字符串。
        assert run_validation(parameters, {"x-a": 1}) == {"x-a": "1"}


class TestDanglingRefs:
    """悬空 ``$ref`` 只拒绝其所在位置，而不是整棵树。"""

    @pytest.mark.parametrize(
        ("parameters", "location"),
        [
            # 属性位置
            (
                {"type": "object", "properties": {"a": {"$ref": "#/$defs/nope"}}},
                "a",
            ),
            # anyOf 分支的索引位置
            ({"anyOf": [{"$ref": "#/gone"}]}, "0"),
            # not 关键字
            ({"not": {"$ref": "#/nope"}}, "root"),
            # $defs 内部
            ({"$defs": {"inner": {"$ref": "#/nope"}}, "type": "object"}, "inner"),
            # allOf 分支的索引位置
            ({"allOf": [{"$ref": "#/nope"}], "type": "object"}, "0"),
        ],
    )
    def test_dangling_ref_is_reported_at_its_own_path(
        self, parameters: dict[str, Any], location: str
    ) -> None:
        with pytest.raises(ValueError) as captured:
            run_validation(parameters, {})
        assert f"  - {location}: Unresolvable $ref" in str(captured.value)

    def test_dangling_ref_traversal_covers_nested_containers(self) -> None:
        dangling = {
            "allOf": [{"$ref": "#/nope"}],
            "prefixItems": [{"$ref": "#/nope2"}],
            "items": {"$ref": "#/nope3"},
        }
        paths = list(_dangling_ref_paths(dangling, dangling))
        assert paths == ["0", "0", "root"]

    def test_dangling_ref_traversal_handles_bare_list_schema(self) -> None:
        # 顶层就是 list 的 schema 也要遍历到，路径按索引拼接。
        paths = list(_dangling_ref_paths([{"$ref": "#/nope"}, {"type": "string"}], {}))
        assert paths == ["0"]

    def test_resolvable_ref_yields_no_dangling_path(self) -> None:
        schema = {
            "$defs": {"inner": {"type": "string"}},
            "type": "object",
            "properties": {"a": {"$ref": "#/$defs/inner"}},
        }
        assert list(_dangling_ref_paths(schema, schema)) == []

    def test_unresolvable_pointer_outside_tree_is_handled(self) -> None:
        # iter_errors 内部抛出的 PointerToNowhere 要变成格式化错误而不是崩溃。
        schema: dict[str, Any] = {
            "type": "object",
            "if": {"properties": {"a": {"const": 1}}},
            "then": {"$ref": "#/nowhere"},
        }
        errors = _validate(get_validator(schema), {"a": 1}, schema)
        assert errors and errors[0][0] == "root"
        assert "PointerToNowhere" in errors[0][1]

    @pytest.mark.parametrize(
        ("ref", "expected"),
        [
            ("#/$defs/inner", {"type": "string"}),
            ("#/$defs/list/0", "first"),
            ("#/$defs/list/1", "second"),
            ("external.json", None),
            ("#/$defs/missing", None),
            ("#/$defs/list/9", None),
        ],
    )
    def test_ref_resolution(self, ref: str, expected: Any) -> None:
        root: dict[str, Any] = {
            "type": "object",
            "$defs": {"inner": {"type": "string"}, "list": ["first", "second"]},
        }
        assert _resolve_ref(root, ref) == expected

    def test_ref_to_root_returns_the_whole_document(self) -> None:
        root: dict[str, Any] = {
            "type": "object",
            "$defs": {"inner": {"type": "string"}},
        }
        assert _resolve_ref(root, "#") is root

    def test_pointer_escapes_work_inside_refs(self) -> None:
        # $defs 的键名里含 "/" 或 "~" 时，JSON Pointer 必须用 ~1 / ~0 引用。
        root: dict[str, Any] = {
            "$defs": {
                "a/b": {"type": "object", "properties": {"x/y": {"type": "string"}}},
                "t~u": {"type": "integer"},
            }
        }
        assert _resolve_ref(root, "#/$defs/a~1b") == {
            "type": "object",
            "properties": {"x/y": {"type": "string"}},
        }
        assert _resolve_ref(root, "#/$defs/t~0u") == {"type": "integer"}

    def test_ref_with_escaped_key_is_coerced_end_to_end(self) -> None:
        parameters = {
            "$defs": {"t~u": {"type": "integer"}},
            "type": "object",
            "properties": {"v": {"$ref": "#/$defs/t~0u"}},
        }
        assert run_validation(parameters, {"v": "5"}) == {"v": 5}

    def test_ref_with_escaped_property_key_is_coerced_inside_object(self) -> None:
        parameters = {
            "$defs": {
                "obj": {"type": "object", "properties": {"x/y": {"type": "string"}}}
            },
            "type": "object",
            "properties": {"o": {"$ref": "#/$defs/obj"}},
        }
        assert run_validation(parameters, {"o": {"x/y": 9}}) == {"o": {"x/y": "9"}}


class TestCoercion:
    """``_coerce`` 的四类强制转换路径。"""

    def test_single_value_becomes_single_element_array(self) -> None:
        parameters = {"type": "object", "properties": {"tags": {"type": "array"}}}
        assert run_validation(parameters, {"tags": "solo"}) == {"tags": ["solo"]}

    def test_any_of_branch_selection_picks_the_convertible_branch(self) -> None:
        parameters = {
            "type": "object",
            "properties": {
                # 没有 string 分支时，"7" 必须靠 integer 分支转换才合法。
                "value": {"anyOf": [{"type": "integer"}, {"type": "boolean"}]}
            },
        }
        assert run_validation(parameters, {"value": "7"}) == {"value": 7}

    def test_any_of_stops_at_first_branch_that_accepts_the_value(self) -> None:
        # 有 string 分支时 "7" 本来就合法，_coerce 不做任何转换。
        parameters = {
            "type": "object",
            "properties": {
                "value": {"anyOf": [{"type": "integer"}, {"type": "string"}]}
            },
        }
        assert run_validation(parameters, {"value": "7"}) == {"value": "7"}

    def test_one_of_branch_selection_converts_when_a_branch_accepts(self) -> None:
        parameters = {
            "type": "object",
            "properties": {
                "value": {"oneOf": [{"type": "integer"}, {"type": "boolean"}]}
            },
        }
        assert run_validation(parameters, {"value": "7"}) == {"value": 7}

    def test_one_of_branch_selection_falls_through_when_no_branch_accepts(self) -> None:
        parameters = {
            "type": "object",
            "properties": {
                "value": {"oneOf": [{"type": "integer"}, {"type": "boolean"}]}
            },
        }
        # "nope" 两个分支都转不了，原值返回，由校验器报 oneOf 错误。
        with pytest.raises(
            ValueError, match="is not valid under any of the given schemas"
        ):
            run_validation(parameters, {"value": "nope"})

    def test_ref_is_dereferenced_then_siblings_apply(self) -> None:
        parameters = {
            "$defs": {"count": {"type": "integer"}},
            "type": "object",
            "properties": {
                "n": {"$ref": "#/$defs/count"},
                # $ref 的兄弟关键字在 _coerce 里单独再跑一遍。
                "m": {"$ref": "#/$defs/count", "description": "count"},
            },
        }
        assert run_validation(parameters, {"n": "42", "m": "43"}) == {"n": 42, "m": 43}

    def test_unresolvable_ref_leaves_value_untouched(self) -> None:
        assert _coerce({"$ref": "#/gone"}, "keep", {}, set()) == "keep"

    def test_recursive_schema_guard_terminates(self) -> None:
        # 自引用 schema 配自引用值：没有 (schema, value) 保护就会无限递归。
        schema: dict[str, Any] = {
            "type": "object",
            "properties": {"child": {"$ref": "#"}},
        }
        cyclic: dict[str, Any] = {}
        cyclic["child"] = cyclic
        result = _coerce(schema, cyclic, schema, set())
        assert result["child"] is cyclic

    @pytest.mark.timeout(_RECURSION_TIMEOUT_SECONDS)
    def test_recursive_schema_guard_is_bounded_by_hard_timeout(self) -> None:
        # 同一个递归值反复穿过深层的 $ref 链，保护必须在有限步内停下。
        # 硬超时：保护一旦被去掉，这条不能把测试进程拖死。
        schema: dict[str, Any] = {
            "type": "object",
            "properties": {"child": {"$ref": "#/$defs/node"}},
            "$defs": {"node": {"$ref": "#"}},
        }
        cyclic: dict[str, Any] = {}
        cyclic["child"] = {"child": cyclic}
        assert _coerce(schema, cyclic, schema, set()) is not None

    def test_optional_null_is_dropped_like_omission(self) -> None:
        parameters = {
            "type": "object",
            "properties": {"a": {"type": "string"}},
            "additionalProperties": False,
        }
        # 非必填的 null 被丢弃，等同没传。
        assert run_validation(parameters, {"a": None}) == {}

    def test_required_null_is_coerced_rather_than_dropped(self) -> None:
        parameters = {
            "type": "object",
            "properties": {"a": {"type": "string"}},
            "required": ["a"],
        }
        # 必填属性不享有"可选 null 丢弃"待遇，且 string 类型把 None 转成 "null"。
        assert run_validation(parameters, {"a": None}) == {"a": "null"}

    def test_nested_object_and_list_items_are_coerced(self) -> None:
        parameters = {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "prefixItems": [{"type": "integer"}],
                    "items": {"type": "string"},
                }
            },
        }
        # 第一个元素走 prefixItems，其余走 items。
        assert run_validation(parameters, {"items": ["1", 2, 3]}) == {
            "items": [1, "2", "3"]
        }

    def test_pattern_and_additional_properties_are_coerced(self) -> None:
        parameters = {
            "type": "object",
            "patternProperties": {"^n-": {"type": "integer"}},
            "additionalProperties": {"type": "boolean"},
        }
        assert run_validation(parameters, {"n-a": "1", "other": "true"}) == {
            "n-a": 1,
            "other": True,
        }

    def test_non_dict_schema_is_returned_as_is(self) -> None:
        # JSON Schema 允许布尔 schema；这里的实现原值返回。
        assert _coerce(True, "value", {}, set()) == "value"

    def test_accepting_schema_short_circuits(self) -> None:
        schema: dict[str, Any] = {"type": "integer"}
        assert _coerce(schema, 7, schema, set()) == 7


class TestScalarConversion:
    """``_convert_scalar`` 的 Ajv 风格转换表。"""

    @pytest.mark.parametrize(
        ("types", "value", "expected"),
        [
            (["boolean"], "true", True),
            (["boolean"], "false", False),
            (["boolean"], 1, True),
            (["boolean"], 0, False),
            (["integer"], "42.9", 42),
            (["number"], "42", 42),
            (["number"], "42.5", 42.5),
            (["number"], "4e3", 4000.0),
            (["string"], None, "null"),
            (["string"], True, "true"),
            (["string"], False, "false"),
            (["string"], 5, "5"),
            (["null"], "", None),
            (["array"], 7, [7]),
        ],
    )
    def test_conversion_table(
        self, types: list[str], value: Any, expected: Any
    ) -> None:
        assert _convert_scalar(types, value) == expected

    @pytest.mark.parametrize(
        ("types", "value"),
        [([], 1), (["integer"], "abc"), (["number"], "bad"), (["boolean"], "nope")],
    )
    def test_unconvertible_values_return_omit(
        self, types: list[str], value: Any
    ) -> None:
        assert _convert_scalar(types, value) is _OMIT

    def test_boolean_is_not_treated_as_integer_like_number(self) -> None:
        # bool 是 int 的子类，但这里必须排除，否则 True 会被当成 1。
        assert _convert_scalar(["boolean"], True) is _OMIT


class TestInternals:
    """其余内部辅助函数的边界。"""

    def test_accepts_returns_false_for_uncompilable_schema(self) -> None:
        assert _accepts({"type": 123}, "x") is False

    def test_accepts_returns_true_for_valid_value(self) -> None:
        assert _accepts({"type": "integer"}, 3) is True

    def test_item_schema_prefers_prefix_items(self) -> None:
        assert _item_schema(0, [{"a": 1}], None) == {"a": 1}

    def test_item_schema_falls_back_to_items_past_prefix(self) -> None:
        assert _item_schema(2, [{"a": 1}], {"b": 2}) == {"b": 2}

    def test_item_schema_without_prefix_items(self) -> None:
        assert _item_schema(0, None, {"type": "string"}) == {"type": "string"}

    def test_item_schema_without_any_constraint(self) -> None:
        assert _item_schema(0, None, None) == {}

    def test_format_error_falls_back_to_raw_message(self) -> None:
        schema = {"type": "string"}
        validator = get_validator(schema)
        raw_errors = list(validator.iter_errors(5))
        assert raw_errors
        formatted = _format_error(raw_errors[0])
        assert formatted == [("root", "5 is not of type 'string'")]

    def test_format_error_required_without_instance_dict(self) -> None:
        # jsonschema 对非 dict 实例本就不报 required；这里用合成错误直接打那条守卫，
        # 确认 required 错误遇到非 dict 实例时回落到原始消息而不是崩。
        error = ValidationError(
            "'a' is a required property",
            validator="required",
            validator_value=["a"],
            instance="not-a-dict",
            schema={"required": ["a"]},
        )
        assert _format_error(error) == [("root", "'a' is a required property")]

    def test_format_error_required_names_each_missing_property(self) -> None:
        error = ValidationError(
            "'a' is a required property",
            validator="required",
            validator_value=["a", "b"],
            instance={"b": 1},
            schema={"required": ["a", "b"]},
        )
        assert _format_error(error) == [("a", "Required property is missing")]


class TestJsonRoundTrip:
    """校验结果仍可序列化，工具参数要能进 JSON。"""

    def test_coerced_arguments_are_json_serializable(self) -> None:
        parameters = {
            "type": "object",
            "properties": {
                "n": {"type": "integer"},
                "tags": {"type": "array"},
                "flag": {"type": "boolean"},
            },
        }
        validated = run_validation(parameters, {"n": "12", "tags": "x", "flag": "true"})
        assert json.loads(json.dumps(validated)) == {
            "n": 12,
            "tags": ["x"],
            "flag": True,
        }


def test_validator_cache_is_bounded_between_calls() -> None:
    """缓存不得随调用次数无限增长，这是模块级状态唯一的长期风险。"""
    from ai.utils.validation import _MAX_VALIDATOR_CACHE_ENTRIES

    for index in range(_MAX_VALIDATOR_CACHE_ENTRIES + 5):
        get_validator({"type": "object", "title": f"bounded-{index}"})
    assert len(_validator_cache) <= _MAX_VALIDATOR_CACHE_ENTRIES

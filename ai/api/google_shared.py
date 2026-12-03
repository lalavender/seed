"""Google Generative AI 与 Google Vertex 的共享工具。

包含思考档位映射、消息/工具转换与停止原因映射。Wire 枚举在这里使用普通字符串，
而不是 ``@google/genai`` 的枚举。
"""

import re
from typing import Any, Literal, cast

from ..model.models_thinking import clamp_thinking_level
from ..providers.model_schema import ThinkingLevel
from ..types import Model, StopReason, Tool, TranscriptContext
from ..utils.sanitize_unicode import sanitize_surrogates
from ..utils.transcript import collapse_system_messages, without_initial_system_message
from .core.constrained_sampling import (
    get_json_schema_tool_parameters,
    resolve_json_schema_strict_sampling,
)
from .core.transform_messages import transform_messages

#: Gemini 3 模型的 thinking 级别；对应 Google 的 ``ThinkingLevel`` 枚举。
type GoogleApiThinkingLevel = Literal[
    "THINKING_LEVEL_UNSPECIFIED", "MINIMAL", "LOW", "MEDIUM", "HIGH"
]
type ResolvedGoogleThinkingLevel = Literal["minimal", "low", "medium", "high"]

#: ``FunctionCallingConfigMode`` 的线格式模式。
type FunctionCallingConfigMode = Literal[
    "MODE_UNSPECIFIED", "AUTO", "ANY", "NONE", "VALIDATED"
]


def resolve_google_thinking_level(
    model: Model[Any], level: ThinkingLevel
) -> ResolvedGoogleThinkingLevel:
    """把支持的 seed 级别或模型特定的 Google 映射解析为标准级别。"""
    mapped = (model.get("thinkingLevelMap") or {}).get(level)
    resolved_level = mapped.lower() if isinstance(mapped, str) else level
    if resolved_level in ("minimal", "low", "medium", "high"):
        return cast("ResolvedGoogleThinkingLevel", resolved_level)
    raise RuntimeError(
        f"Unsupported Google thinking level mapping for {model['provider']}/{model['id']}: "
        f"{level} -> {mapped}"
    )


def uses_google_thinking_level(model: Model[Any]) -> bool:
    """模型是否使用 Gemini 的离散 ``thinkingLevel`` 控制。

    否则使用基于 token 的 ``thinkingBudget`` 控制。支持的级别来自模型的 ``thinkingLevelMap``；这里只选择线格式。
    """
    id = model["id"].lower()
    return (
        # Gemini 3 Pro/Flash，可带或不带次版本号。
        re.search(r"gemini-3(?:\.\d+)?-(?:pro|flash)", id) is not None
        # Gemini 4 及更高版本。
        or re.search(r"gemini-(?:[4-9]|[1-9]\d)", id) is not None
        or id == "gemini-flash-latest"
        or id == "gemini-flash-lite-latest"
        # 两种托管的 Gemma 4 命名形式。
        or re.search(r"gemma-?4", id) is not None
    )


def to_google_thinking_level(
    level: ResolvedGoogleThinkingLevel,
) -> GoogleApiThinkingLevel:
    return cast(
        "GoogleApiThinkingLevel",
        {
            "minimal": "MINIMAL",
            "low": "LOW",
            "medium": "MEDIUM",
            "high": "HIGH",
        }[level],
    )


def to_google_sdk_thinking_level(
    level: GoogleApiThinkingLevel,
) -> GoogleApiThinkingLevel:
    """SDK 的 ``ThinkingLevel`` 枚举携带相同的线格式字符串。"""
    return level


def get_disabled_google_thinking_config(model: Model[Any]) -> dict[str, Any]:
    if not uses_google_thinking_level(model):
        return {"thinkingBudget": 0}

    fallback = clamp_thinking_level(model, "off")
    if fallback == "off":
        return {"thinkingBudget": 0}

    resolved_level = resolve_google_thinking_level(model, fallback)
    api_level = to_google_thinking_level(resolved_level)
    return {"thinkingLevel": to_google_sdk_thinking_level(api_level)}


def is_thinking_part(part: dict[str, Any]) -> bool:
    """``thought: true`` 是 thinking 内容的确定标记。"""
    return part.get("thought") is True


def retain_thought_signature(existing: str | None, incoming: str | None) -> str | None:
    """在同一流式块内保留最后一个非空签名。"""
    if isinstance(incoming, str) and incoming:
        return incoming
    return existing


# 对 Google API 而言，thought 签名必须是 base64（TYPE_BYTES）。
_BASE64_SIGNATURE_PATTERN = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")


def is_valid_thought_signature(signature: str | None) -> bool:
    if not signature:
        return False
    if len(signature) % 4 != 0:
        return False
    return _BASE64_SIGNATURE_PATTERN.match(signature) is not None


def resolve_thought_signature(
    is_same_provider_and_model: bool, signature: str | None
) -> str | None:
    """只保留来自同一 provider/模型且 base64 合法的签名。"""
    return (
        signature
        if is_same_provider_and_model and is_valid_thought_signature(signature)
        else None
    )


def requires_tool_call_id(model_id: str) -> bool:
    """通过 Google API 访问且需要显式工具调用 ID 的模型。"""
    gemini_major_version = _get_gemini_major_version(model_id)
    return model_id.startswith(("claude-", "gpt-oss-")) or (
        gemini_major_version is not None and gemini_major_version >= 3
    )


def _get_gemini_major_version(model_id: str) -> int | None:
    match = re.match(r"^gemini(?:-live)?-(\d+)", model_id.lower())
    return int(match.group(1)) if match else None


def supports_multimodal_function_response(model_id: str) -> bool:
    gemini_major_version = _get_gemini_major_version(model_id)
    if gemini_major_version is not None:
        return gemini_major_version >= 3
    return True


def convert_messages(
    model: Model[Any], context: TranscriptContext
) -> list[dict[str, Any]]:
    """把内部消息转换为 Gemini ``Content[]`` 格式。"""
    # Gemini 没有会话中途 system 消息；开头的 prompt 作为
    # systemInstruction 发送。
    conversation = without_initial_system_message(
        collapse_system_messages(context)["messages"]
    )

    def normalize_tool_call_id(id: str) -> str:
        if not requires_tool_call_id(model["id"]):
            return id
        return re.sub(r"[^a-zA-Z0-9_-]", "_", id)[:64]

    transformed_messages: list[Any] = transform_messages(
        conversation, model, lambda id, _m, _s: normalize_tool_call_id(id)
    )

    contents: list[dict[str, Any]] = []
    for msg in transformed_messages:
        if msg["role"] == "user":
            if isinstance(msg["content"], str):
                contents.append(
                    {
                        "role": "user",
                        "parts": [{"text": sanitize_surrogates(msg["content"])}],
                    }
                )
            else:
                parts: list[dict[str, Any]] = [
                    {"text": sanitize_surrogates(item["text"])}
                    if item["type"] == "text"
                    else {
                        "inlineData": {
                            "mimeType": item["mimeType"],
                            "data": item["data"],
                        }
                    }
                    for item in msg["content"]
                ]
                if not parts:
                    continue
                contents.append({"role": "user", "parts": parts})

        elif msg["role"] == "assistant":
            parts = []
            # 只保留来自同一 provider 和模型的 thinking 块。
            is_same_provider_and_model = (
                msg["provider"] == model["provider"] and msg["model"] == model["id"]
            )

            for block in msg["content"]:
                if block["type"] == "text":
                    thought_signature = resolve_thought_signature(
                        is_same_provider_and_model, block.get("textSignature")
                    )
                    # 跳过空文本块，除非它带有签名：Gemini 可以把
                    # 签名附加到空 part 上，并要求原样回传。
                    if (
                        not block["text"] or not block["text"].strip()
                    ) and not thought_signature:
                        continue
                    text_part: dict[str, Any] = {
                        "text": sanitize_surrogates(block["text"])
                    }
                    if thought_signature:
                        text_part["thoughtSignature"] = thought_signature
                    parts.append(text_part)
                elif block["type"] == "thinking":
                    if is_same_provider_and_model:
                        thought_signature = resolve_thought_signature(
                            is_same_provider_and_model, block.get("thinkingSignature")
                        )
                        if (
                            not block["thinking"] or not block["thinking"].strip()
                        ) and not thought_signature:
                            continue
                        thinking_part: dict[str, Any] = {
                            "thought": True,
                            "text": sanitize_surrogates(block["thinking"]),
                        }
                        if thought_signature:
                            thinking_part["thoughtSignature"] = thought_signature
                        parts.append(thinking_part)
                    else:
                        # 跨 provider/模型：签名不可用，空块
                        # 继续丢弃。
                        if not block["thinking"] or not block["thinking"].strip():
                            continue
                        parts.append({"text": sanitize_surrogates(block["thinking"])})
                elif block["type"] == "toolCall":
                    thought_signature = resolve_thought_signature(
                        is_same_provider_and_model, block.get("thoughtSignature")
                    )
                    function_call: dict[str, Any] = {
                        "name": block["name"],
                        "args": block.get("arguments") or {},
                    }
                    if requires_tool_call_id(model["id"]):
                        function_call["id"] = block["id"]
                    call_part: dict[str, Any] = {"functionCall": function_call}
                    if thought_signature:
                        call_part["thoughtSignature"] = thought_signature
                    parts.append(call_part)

            if not parts:
                continue
            contents.append({"role": "model", "parts": parts})

        elif msg["role"] == "toolResult":
            text_content = [
                block for block in msg["content"] if block["type"] == "text"
            ]
            text_result = "\n".join(block["text"] for block in text_content)
            image_content = (
                [block for block in msg["content"] if block["type"] == "image"]
                if "image" in model["input"]
                else []
            )

            has_text = bool(text_result.strip())
            has_images = bool(image_content)
            model_supports_multimodal_function_response = (
                supports_multimodal_function_response(model["id"])
            )

            # 成功使用 "output" 键，错误使用 "error" 键。
            response_value = (
                sanitize_surrogates(text_result)
                if has_text
                else "(see attached image)"
                if has_images
                else ""
            )
            image_parts: list[dict[str, Any]] = [
                {"inlineData": {"mimeType": block["mimeType"], "data": block["data"]}}
                for block in image_content
            ]

            include_id = requires_tool_call_id(model["id"])
            function_response: dict[str, Any] = {
                "name": msg["toolName"],
                "response": {"error" if msg["isError"] else "output": response_value},
            }
            if has_images and model_supports_multimodal_function_response:
                function_response["parts"] = image_parts
            if include_id:
                function_response["id"] = msg["toolCallId"]
            function_response_part: dict[str, Any] = {
                "functionResponse": function_response
            }

            # Cloud Code Assist 要求所有函数响应放在同一条 user 消息中。
            last_content = contents[-1] if contents else None
            if (
                last_content is not None
                and last_content["role"] == "user"
                and any("functionResponse" in part for part in last_content["parts"])
            ):
                last_content["parts"].append(function_response_part)
            else:
                contents.append({"role": "user", "parts": [function_response_part]})

            # 对 Gemini < 3，把图片放在单独的 user 消息中。
            if has_images and not model_supports_multimodal_function_response:
                contents.append(
                    {
                        "role": "user",
                        "parts": [{"text": "Tool result image:"}, *image_parts],
                    }
                )

    return contents


JSON_SCHEMA_META_DECLARATIONS = {
    "$schema",
    "$id",
    "$anchor",
    "$dynamicAnchor",
    "$vocabulary",
    "$comment",
    "$defs",
    "definitions",
}


def sanitize_for_open_api(schema: Any) -> Any:
    """从 schema 对象中移除元声明。"""
    if not isinstance(schema, dict):
        return schema
    return {
        key: sanitize_for_open_api(value)
        for key, value in schema.items()
        if key not in JSON_SCHEMA_META_DECLARATIONS
    }


#: 值是名称到子 schema 映射的 schema 关键字。
JSON_SCHEMA_NAME_MAPS = {
    "properties",
    "patternProperties",
    "$defs",
    "definitions",
    "dependentSchemas",
    "dependencies",
}

#: 包含子 schema 或子 schema 数组的关键字，而不是字面数据。
JSON_SCHEMA_SUBSCHEMAS = {
    "additionalProperties",
    "unevaluatedProperties",
    "propertyNames",
    "items",
    "prefixItems",
    "additionalItems",
    "unevaluatedItems",
    "contains",
    "allOf",
    "anyOf",
    "oneOf",
    "not",
    "if",
    "then",
    "else",
    "contentSchema",
}


def rewrite_const_as_enum(schema: Any, is_name_map: bool = False) -> Any:
    """把字符串和数字的 ``const`` 值改写为单值 ``enum``。

    Gemini 在 ``parametersJsonSchema`` 中忽略 ``const``，但支持 ``enum``。
    """
    if isinstance(schema, list):
        return [rewrite_const_as_enum(item) for item in schema]
    if not isinstance(schema, dict):
        return schema

    result: dict[str, Any] = {}
    for key, value in schema.items():
        if is_name_map or key in JSON_SCHEMA_SUBSCHEMAS:
            result[key] = rewrite_const_as_enum(value)
        elif key in JSON_SCHEMA_NAME_MAPS:
            result[key] = rewrite_const_as_enum(value, True)
        else:
            result[key] = value
    if not is_name_map and "const" in result and result.get("enum") is None:
        value = result["const"]
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            del result["const"]
            result["enum"] = [value]
    return result


def convert_tools(
    tools: list[Tool], use_parameters: bool = False, supports_strict_mode: bool = True
) -> list[dict[str, Any]] | None:
    """把工具转换为 Gemini function 声明。

    ``parametersJsonSchema`` 支持完整 JSON Schema；``parameters`` 使用旧版 OpenAPI 3.03 Schema，用于 Cloud Code Assist 搭配 Claude 模型。
    """
    if not tools:
        return None
    declarations: list[dict[str, Any]] = []
    for tool in tools:
        strict = resolve_json_schema_strict_sampling(tool, supports_strict_mode)
        parameters = get_json_schema_tool_parameters(tool, strict)
        declaration: dict[str, Any] = {
            "name": tool["name"],
            "description": tool["description"],
        }
        if use_parameters:
            declaration["parameters"] = sanitize_for_open_api(parameters)
        else:
            declaration["parametersJsonSchema"] = rewrite_const_as_enum(parameters)
        declarations.append(declaration)
    return [{"functionDeclarations": declarations}]


def supports_google_strict_tool_sampling(model_id: str) -> bool:
    """Gemini 3+ 在 validated 工具调用模式下强制要求函数参数。"""
    major_version = _get_gemini_major_version(model_id)
    return major_version is not None and major_version >= 3


def map_tool_choice(choice: str) -> FunctionCallingConfigMode:
    if choice == "auto":
        return "AUTO"
    if choice == "none":
        return "NONE"
    if choice == "any":
        return "ANY"
    return "AUTO"


def resolve_google_function_calling_mode(
    tools: list[Tool], tool_choice: str | None, supports_strict_mode: bool
) -> FunctionCallingConfigMode | None:
    use_strict_mode = any(
        resolve_json_schema_strict_sampling(tool, supports_strict_mode) is True
        for tool in tools
    )
    if tool_choice in ("none", "any"):
        return map_tool_choice(tool_choice)
    if use_strict_mode:
        return "VALIDATED"
    return map_tool_choice(tool_choice) if tool_choice else None


_STOP_REASONS: dict[str, StopReason] = {
    "STOP": "stop",
    "MAX_TOKENS": "length",
    "CONTINUATION": "length",
}


_ERROR_FINISH_REASONS = {
    "BLOCKLIST",
    "PROHIBITED_CONTENT",
    "SPII",
    "SAFETY",
    "IMAGE_SAFETY",
    "IMAGE_PROHIBITED_CONTENT",
    "IMAGE_RECITATION",
    "IMAGE_OTHER",
    "RECITATION",
    "FINISH_REASON_UNSPECIFIED",
    "OTHER",
    "LANGUAGE",
    "MALFORMED_FUNCTION_CALL",
    "UNEXPECTED_TOOL_CALL",
    "TOO_MANY_TOOL_CALLS",
    "NO_IMAGE",
}


def map_stop_reason(reason: str) -> StopReason:
    """把 Gemini 的 ``FinishReason`` 映射为 seed 停止原因。"""
    if reason in _STOP_REASONS:
        return _STOP_REASONS[reason]
    if reason in _ERROR_FINISH_REASONS:
        return "error"
    raise RuntimeError(f"Unhandled stop reason: {reason}")

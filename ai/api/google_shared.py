"""

Shared utilities for the Google Generative AI and Google Vertex providers:
thinking level mapping, message/tool conversion, stop reason mapping, and the
SDK-error-aware retry wrapper. Wire enums are plain strings here instead of the
``@google/genai`` enums.
"""

import re
from collections.abc import Awaitable, Callable
from typing import Any, Literal, cast

from ..model.models_thinking import clamp_thinking_level
from ..providers.model_schema import ThinkingLevel
from ..types import Model, StopReason, StreamOptions, Tool, TranscriptContext
from ..utils.provider_retry import ProviderRetryOptions, retry_provider_request
from ..utils.sanitize_unicode import sanitize_surrogates
from ..utils.transcript import collapse_system_messages, without_initial_system_message
from .core.constrained_sampling import (
    get_json_schema_tool_parameters,
    resolve_json_schema_strict_sampling,
)
from .core.transform_messages import transform_messages

type GoogleApiType = Literal["google-generative-ai", "google-vertex"]

#: Thinking level for Gemini 3 models; mirrors Google's ``ThinkingLevel`` enum.
type GoogleApiThinkingLevel = Literal[
    "THINKING_LEVEL_UNSPECIFIED", "MINIMAL", "LOW", "MEDIUM", "HIGH"
]
type ResolvedGoogleThinkingLevel = Literal["minimal", "low", "medium", "high"]

#: Wire modes of ``FunctionCallingConfigMode``.
type FunctionCallingConfigMode = Literal[
    "MODE_UNSPECIFIED", "AUTO", "ANY", "NONE", "VALIDATED"
]


def resolve_google_thinking_level(
    model: Model[Any], level: ThinkingLevel
) -> ResolvedGoogleThinkingLevel:
    """Resolve a supported seed level or model-specific Google mapping to a standard level."""
    mapped = (model.get("thinkingLevelMap") or {}).get(level)
    resolved_level = mapped.lower() if isinstance(mapped, str) else level
    if resolved_level in ("minimal", "low", "medium", "high"):
        return cast("ResolvedGoogleThinkingLevel", resolved_level)
    raise RuntimeError(
        f"Unsupported Google thinking level mapping for {model['provider']}/{model['id']}: "
        f"{level} -> {mapped}"
    )


def uses_google_thinking_level(model: Model[Any]) -> bool:
    """Whether the model uses Gemini's discrete ``thinkingLevel`` control.

    The token-based ``thinkingBudget`` control is used otherwise. Supported levels
    come from the model's ``thinkingLevelMap``; this only selects the wire format.
    """
    id = model["id"].lower()
    return (
        # Gemini 3 Pro/Flash with or without a minor version.
        re.search(r"gemini-3(?:\.\d+)?-(?:pro|flash)", id) is not None
        # Gemini 4 and later.
        or re.search(r"gemini-(?:[4-9]|[1-9]\d)", id) is not None
        or id == "gemini-flash-latest"
        or id == "gemini-flash-lite-latest"
        # Both hosted Gemma 4 naming forms.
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
    """The SDK's ``ThinkingLevel`` enum carries the same wire strings."""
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
    """``thought: true`` is the definitive marker for thinking content."""
    return part.get("thought") is True


def retain_thought_signature(existing: str | None, incoming: str | None) -> str | None:
    """Keep the last non-empty signature within the same streamed block."""
    if isinstance(incoming, str) and incoming:
        return incoming
    return existing


# Thought signatures must be base64 for Google APIs (TYPE_BYTES).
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
    """Only keep signatures from the same provider/model and with valid base64."""
    return (
        signature
        if is_same_provider_and_model and is_valid_thought_signature(signature)
        else None
    )


def requires_tool_call_id(model_id: str) -> bool:
    """Models via Google APIs that require explicit tool call IDs."""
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
    """Convert internal messages to Gemini ``Content[]`` format."""
    # Gemini has no mid-conversation system messages; the leading prompt is sent
    # as systemInstruction.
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
            # Only keep thinking blocks from the same provider and model.
            is_same_provider_and_model = (
                msg["provider"] == model["provider"] and msg["model"] == model["id"]
            )

            for block in msg["content"]:
                if block["type"] == "text":
                    thought_signature = resolve_thought_signature(
                        is_same_provider_and_model, block.get("textSignature")
                    )
                    # Skip empty text blocks unless they carry a signature: Gemini can
                    # attach the signature to an empty part and requires it echoed back.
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
                        # Cross-provider/model: the signature is unusable, empty blocks
                        # stay dropped.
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

            # Use the "output" key for success and "error" for errors.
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

            # Cloud Code Assist requires all function responses in a single user turn.
            last_content = contents[-1] if contents else None
            if (
                last_content is not None
                and last_content["role"] == "user"
                and any("functionResponse" in part for part in last_content["parts"])
            ):
                last_content["parts"].append(function_response_part)
            else:
                contents.append({"role": "user", "parts": [function_response_part]})

            # For Gemini < 3, add images in a separate user message.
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
    """Strip meta-declarations from a schema object."""
    if not isinstance(schema, dict):
        return schema
    return {
        key: sanitize_for_open_api(value)
        for key, value in schema.items()
        if key not in JSON_SCHEMA_META_DECLARATIONS
    }


#: Schema keywords whose values map names to subschemas.
JSON_SCHEMA_NAME_MAPS = {
    "properties",
    "patternProperties",
    "$defs",
    "definitions",
    "dependentSchemas",
    "dependencies",
}

#: Keywords containing a subschema or an array of subschemas, not literal data.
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
    """Rewrite string and number ``const`` values to single-value ``enum``s.

    Gemini ignores ``const`` in ``parametersJsonSchema`` but honors ``enum``.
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
    """Convert tools to Gemini function declarations.

    ``parametersJsonSchema`` supports full JSON Schema; ``parameters`` uses the
    legacy OpenAPI 3.03 Schema for Cloud Code Assist with Claude models.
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
    """Gemini 3+ enforces required function parameters in validated tool-calling modes."""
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
    """Map a Gemini ``FinishReason`` to a seed stop reason."""
    if reason in _STOP_REASONS:
        return _STOP_REASONS[reason]
    if reason in _ERROR_FINISH_REASONS:
        return "error"
    raise RuntimeError(f"Unhandled stop reason: {reason}")


def retry_google_request[T](
    request: Callable[[], Awaitable[T]],
    options: StreamOptions | None = None,
) -> Awaitable[T]:
    """Run a Google GenAI request with the shared provider retry policy.

    The SDK's ``ApiError`` has ``status`` but no ``headers``; the missing attribute
    is normalized to None so ``retryProviderRequest`` classifies it.
    """
    options = options or {}

    async def wrapped() -> T:
        try:
            return await request()
        except Exception as error:
            if isinstance(error, BaseException) and hasattr(error, "status"):
                try:
                    if not hasattr(error, "headers"):
                        setattr(error, "headers", None)  # noqa: B010 - mirrors the TS mutation
                except AttributeError, TypeError:
                    pass
            raise

    retry_options: ProviderRetryOptions = {}
    if (max_retries_value := options.get("maxRetries")) is not None:
        retry_options["maxRetries"] = max_retries_value
    if (max_retry_delay_ms_value := options.get("maxRetryDelayMs")) is not None:
        retry_options["maxRetryDelayMs"] = max_retry_delay_ms_value
    if (signal_value := options.get("signal")) is not None:
        retry_options["signal"] = signal_value
    return retry_provider_request(wrapped, retry_options)

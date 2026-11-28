"""Reasoning-detail helpers.

Providers replay structured reasoning through ``reasoning_details``. Seed stores
the serialized details in a thinking block's ``thinkingSignature`` (or, for
older transcripts, an encrypted detail in a tool call's ``thoughtSignature``).
"""

import json
from typing import Any, cast

OPENAI_COMPLETIONS_REASONING_FIELDS = (
    "reasoning",
    "reasoning_content",
    "reasoning_text",
)


def is_reasoning_detail_object(detail: Any) -> bool:
    return isinstance(detail, dict)


def has_valid_common_reasoning_detail_fields(candidate: dict[str, Any]) -> bool:
    id = candidate.get("id")
    format_ = candidate.get("format")
    index = candidate.get("index")
    return (
        (id is None or isinstance(id, str))
        and (format_ is None or isinstance(format_, str))
        and (index is None or isinstance(index, (int, float)))
    )


def is_open_ai_reasoning_detail(detail: Any) -> bool:
    if not is_reasoning_detail_object(
        detail
    ) or not has_valid_common_reasoning_detail_fields(detail):
        return False
    type_ = detail.get("type")
    if type_ == "reasoning.summary":
        return isinstance(detail.get("summary"), str)
    if type_ == "reasoning.encrypted":
        return isinstance(detail.get("data"), str)
    if type_ == "reasoning.text":
        signature = detail.get("signature")
        return isinstance(detail.get("text"), str) and (
            signature is None or isinstance(signature, str)
        )
    return False


def parse_open_ai_reasoning_details(
    signature: str | None,
) -> list[dict[str, Any]] | None:
    """Parse a thinking block's signature into reasoning details."""
    if not signature:
        return None
    try:
        parsed = json.loads(signature)
    except ValueError:
        return None
    if (
        isinstance(parsed, list)
        and parsed
        and all(is_open_ai_reasoning_detail(d) for d in parsed)
    ):
        return parsed
    return None


def parse_legacy_encrypted_reasoning_detail(
    signature: str | None,
) -> dict[str, Any] | None:
    """Parse an encrypted reasoning detail stored on a tool call's thought signature."""
    if not signature:
        return None
    try:
        parsed = json.loads(signature)
    except ValueError:
        return None
    if (
        is_open_ai_reasoning_detail(parsed)
        and parsed.get("type") == "reasoning.encrypted"
        and isinstance(parsed.get("id"), str)
        and parsed["id"]
        and parsed.get("data")
    ):
        return cast("dict[str, Any]", parsed)
    return None


def fill_missing_common_reasoning_detail_fields(
    target: dict[str, Any], source: dict[str, Any]
) -> None:
    if target.get("id") is None:
        target["id"] = source.get("id")
    if not target.get("format"):
        target["format"] = source.get("format")
    if target.get("index") is None:
        target["index"] = source.get("index")


def append_open_ai_reasoning_detail(
    details: list[dict[str, Any]], detail: dict[str, Any]
) -> None:
    last_detail = details[-1] if details else None
    if (
        detail.get("type") == "reasoning.text"
        and last_detail
        and last_detail.get("type") == "reasoning.text"
    ):
        last_detail["text"] = f"{last_detail.get('text', '')}{detail.get('text', '')}"
        if not last_detail.get("signature"):
            last_detail["signature"] = detail.get("signature")
        fill_missing_common_reasoning_detail_fields(last_detail, detail)
        return
    if (
        detail.get("type") == "reasoning.summary"
        and last_detail
        and last_detail.get("type") == "reasoning.summary"
    ):
        last_detail["summary"] = (
            f"{last_detail.get('summary', '')}{detail.get('summary', '')}"
        )
        fill_missing_common_reasoning_detail_fields(last_detail, detail)
        return
    details.append(dict(detail))


def is_open_ai_completions_reasoning_field(field: str) -> bool:
    return field in OPENAI_COMPLETIONS_REASONING_FIELDS


__all__ = [
    "OPENAI_COMPLETIONS_REASONING_FIELDS",
    "append_open_ai_reasoning_detail",
    "fill_missing_common_reasoning_detail_fields",
    "has_valid_common_reasoning_detail_fields",
    "is_open_ai_completions_reasoning_field",
    "is_open_ai_reasoning_detail",
    "is_reasoning_detail_object",
    "parse_legacy_encrypted_reasoning_detail",
    "parse_open_ai_reasoning_details",
]

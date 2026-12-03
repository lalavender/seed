"""provider 错误体格式化。"""

import json
from typing import Any, NotRequired, TypedDict

MAX_PROVIDER_ERROR_BODY_CHARS = 4000
MAX_CAUSE_DEPTH = 5


class NormalizedProviderError(TypedDict):
    # HTTP 状态码，当能从 SDK 错误对象中提取时。
    status: NotRequired[int]
    # 原始 HTTP body reason，已裁剪并截断到上限。
    body: NotRequired[str]
    # ``error.message``，或非 Error 抛出时的 ``safeJsonStringify(error)``。
    message: str
    # 当 ``message`` 已包含 body 时为 true（没有单独的 body 需要追加）。
    messageCarriesBody: bool


def normalize_provider_error(error: Any) -> NormalizedProviderError:
    if not isinstance(error, BaseException):
        return {"message": safe_json_stringify(error), "messageCarriesBody": False}

    status = _extract_status(error)
    body = _extract_body(error)
    message_carries_body = body is None or body in str(error)
    message = (
        with_cause_detail(error)
        if status is None and body is None
        else (str(error) or type(error).__name__)
    )

    normalized: NormalizedProviderError = {
        "message": message,
        "messageCarriesBody": message_carries_body,
    }
    if status is not None:
        normalized["status"] = status
    if body is not None:
        normalized["body"] = body
    return normalized


def with_cause_detail(error: BaseException) -> str:
    """把最深的 cause 追加到通用消息。

    连接级失败没有状态码或 body，SDK 会用通用消息替换原因。真实原因位于 ``cause`` 链中，通常有两层深。
    """
    deepest: BaseException | None = None
    current: Any = getattr(error, "cause", None)
    for _depth in range(MAX_CAUSE_DEPTH):
        if not isinstance(current, BaseException):
            break
        deepest = current
        current = getattr(current, "cause", None)
    if deepest is None:
        return str(error) or type(error).__name__
    detail = (str(deepest) or type(deepest).__name__).strip()
    code = getattr(deepest, "code", None)
    if (
        isinstance(code, (str, int))
        and not isinstance(code, bool)
        and str(code) not in detail
    ):
        detail = f"{detail} ({code})" if detail else str(code)
    message = str(error) or type(error).__name__
    if not detail or detail in message:
        return message
    return f"{message}: {detail}" if message else detail


def _extract_status(error: BaseException) -> int | None:
    """探测 HTTP 状态：``statusCode`` -> ``status`` -> ``$metadata`` -> ``$response``。"""
    status_code = getattr(error, "statusCode", None)
    if isinstance(status_code, int):
        return status_code
    status = getattr(error, "status", None)
    if isinstance(status, int):
        return status
    metadata = getattr(error, "$metadata", None)
    if isinstance(metadata, dict):
        http_status_code = metadata.get("httpStatusCode")
        if isinstance(http_status_code, int):
            return http_status_code
    response = getattr(error, "$response", None)
    if response is not None:
        response_status = getattr(response, "statusCode", None)
        if isinstance(response_status, int):
            return response_status
    return None


def _extract_body(error: BaseException) -> str | None:
    body_text = _pick_body_text(error)
    if body_text is None:
        return None
    trimmed = body_text.strip()
    if not trimmed:
        return None
    return truncate_error_text(trimmed, MAX_PROVIDER_ERROR_BODY_CHARS)


def _pick_body_text(error: BaseException) -> str | None:
    body = getattr(error, "body", None)
    if isinstance(body, str):
        return body
    sdk_error = getattr(error, "error", None)
    if _is_plain_non_empty_object(sdk_error):
        return safe_json_stringify(sdk_error)
    response = getattr(error, "$response", None)
    response_body = getattr(response, "body", None) if response is not None else None
    if isinstance(response_body, str):
        return response_body
    if _is_readable_stream_like(response_body):
        return None
    if _is_plain_non_empty_object(response_body):
        return safe_json_stringify(response_body)
    return None


def _is_readable_stream_like(value: Any) -> bool:
    return callable(getattr(value, "pipe", None))


def _is_plain_non_empty_object(value: Any) -> bool:
    """只有普通对象才算 HTTP body（SDK 包装类不算）。"""
    if not isinstance(value, dict):
        return False
    return len(value) > 0


def format_provider_error(
    norm: NormalizedProviderError, prefix: str | None = None
) -> str:
    """从归一化错误组合显示字符串。

    - 无前缀：``"<status>: <body>"``
    - 有前缀：``"<prefix> (<status>): <body>"``
    """
    status = norm.get("status")
    body = norm.get("body")
    if norm["messageCarriesBody"] or status is None or body is None:
        if prefix is not None and status is not None:
            return f"{prefix} ({status}): {norm['message']}"
        return norm["message"]
    if prefix is not None:
        return f"{prefix} ({status}): {body}"
    return f"{status}: {body}"


def truncate_error_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return f"{text[:max_chars]}... [truncated {len(text) - max_chars} chars]"


def safe_json_stringify(value: Any) -> str:
    try:
        serialized = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    except TypeError, ValueError:
        return str(value)
    return str(value) if serialized is None else serialized

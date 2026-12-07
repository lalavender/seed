"""HTTP 请求、请求头、错误体格式化与 provider 重试."""

import asyncio
import json
import math
import random
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any, NotRequired, TypedDict, cast

import httpx

from .abort import AbortError, AbortSignal, race_with_abort_signal


def headers_to_record(headers: Iterable[tuple[str, str]] | Any) -> dict[str, str]:
    """把 ``Headers`` 风格对象（``.items()``）转换为普通 record."""
    entries = headers.items() if isinstance(headers, Mapping) else headers
    return dict(cast("Iterable[tuple[str, str]]", entries))


def provider_headers_to_record(
    *header_sources: Mapping[str, str | None] | None,
) -> dict[str, str] | None:
    """大小写不敏感地合并 provider 请求头来源；``None`` 移除名称."""
    merged: dict[str, tuple[str, str]] = {}
    for source in header_sources:
        for name, value in (source or {}).items():
            normalized_name = name.lower()
            merged.pop(normalized_name, None)
            if value is not None:
                merged[normalized_name] = (name, value)
    if not merged:
        return None
    return dict(merged.values())


def lookup_header(headers: Mapping[str, str] | None, name: str) -> str | None:
    """大小写不敏感的请求头读取，与 ``Headers.get()`` 一致."""
    if headers is None:
        return None
    lowered = name.lower()
    for key, value in headers.items():
        if key.lower() == lowered:
            return value
    return None


def has_header(headers: Mapping[str, str | None] | None, name: str) -> bool:
    """请求头中是否存在同名且非空的项，大小写不敏感."""
    if not headers:
        return False
    expected = name.lower()
    return any(
        key.lower() == expected and value is not None and value.strip()
        for key, value in headers.items()
    )


MAX_PROVIDER_ERROR_BODY_CHARS = 4000
MAX_CAUSE_DEPTH = 5


class NormalizedProviderError(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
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
    """把最深的 cause 追加到通用消息.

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
    """探测 HTTP 状态：``statusCode`` -> ``status`` -> ``$metadata`` -> ``$response``."""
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
    """只有普通对象才算 HTTP body（SDK 包装类不算）."""
    if not isinstance(value, dict):
        return False
    return len(value) > 0


def format_provider_error(
    norm: NormalizedProviderError, prefix: str | None = None
) -> str:
    """从归一化错误组合显示字符串.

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


DEFAULT_MAX_RETRY_DELAY_MS = 60_000


class ProviderRetryOptions(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    maxRetries: int
    maxRetryDelayMs: int
    signal: AbortSignal
    # 默认策略会重试，但应立即失败的 HTTP 状态码。
    noRetryStatuses: NotRequired[Sequence[int]]


def _is_provider_error(error: Any) -> bool:
    if not isinstance(error, BaseException):
        return False
    if not hasattr(error, "status") or not hasattr(error, "headers"):
        return False
    status = getattr(error, "status", None)
    headers = getattr(error, "headers", None)
    return (status is None or isinstance(status, int)) and (
        headers is None or isinstance(headers, Mapping)
    )


def _is_retryable_provider_error(error: Any) -> bool:
    """对应固定版本的 OpenAI/Anthropic SDK 重试策略."""
    should_retry = lookup_header(error.headers, "x-should-retry")
    if should_retry == "true":
        return True
    if should_retry == "false":
        return False

    status = error.status
    if status is None:
        return True
    return status in (408, 409, 429) or status >= 500


def _validate_server_retry_delay_ms(
    delay_ms: float, max_retry_delay_ms: int | None, provider_error_message: str
) -> float:
    max_delay_ms = (
        DEFAULT_MAX_RETRY_DELAY_MS if max_retry_delay_ms is None else max_retry_delay_ms
    )
    if max_delay_ms > 0 and delay_ms > max_delay_ms:
        raise RuntimeError(
            f"Server requested {math.ceil(delay_ms / 1000)}s retry delay "
            f"(max: {math.ceil(max_delay_ms / 1000)}s). {provider_error_message}"
        )
    return delay_ms


def _get_retry_delay_ms(
    error: Any, retry_index: int, max_retry_delay_ms: int | None
) -> float:
    retry_after_ms = lookup_header(error.headers, "retry-after-ms")
    if retry_after_ms:
        try:
            value = float(retry_after_ms)
        except ValueError:
            value = math.nan
        if math.isfinite(value):
            return _validate_server_retry_delay_ms(
                value, max_retry_delay_ms, str(error)
            )

    retry_after = lookup_header(error.headers, "retry-after")
    if retry_after:
        try:
            seconds = float(retry_after)
        except ValueError:
            seconds = math.nan
        if math.isnan(seconds):
            delay_ms = _parse_http_date_ms(retry_after) - time.time() * 1000
        else:
            delay_ms = seconds * 1000
        if math.isfinite(delay_ms):
            return _validate_server_retry_delay_ms(
                delay_ms, max_retry_delay_ms, str(error)
            )

    exponential_delay: float = min(0.5 * 2**retry_index, 8) * 1000
    return exponential_delay * (1 - random.random() * 0.25)


def _parse_http_date_ms(value: str) -> float:
    try:
        return parsedate_to_datetime(value).timestamp() * 1000
    except TypeError, ValueError, IndexError:
        return math.nan


def _create_abort_error() -> AbortError:
    return AbortError("Request aborted")


async def _abortable_sleep(ms: float, signal: AbortSignal | None = None) -> None:
    if signal is not None and signal.aborted:
        raise _create_abort_error()
    task = asyncio.ensure_future(asyncio.sleep(max(0, ms) / 1000))
    loop = asyncio.get_running_loop()
    aborted = loop.create_future()

    def on_abort() -> None:
        if not aborted.done():
            aborted.set_result(None)

    if signal is not None:
        signal.add_event_listener("abort", on_abort, once=True)
    try:
        done, _pending = await asyncio.wait(
            {task, aborted}, return_when=asyncio.FIRST_COMPLETED
        )
        if task in done:
            task.result()
            return
        task.cancel()
        raise _create_abort_error()
    finally:
        if signal is not None:
            signal.remove_event_listener("abort", on_abort)


async def retry_provider_request[T](
    request: Callable[[], Awaitable[T]], options: ProviderRetryOptions | None = None
) -> T:
    """用可中断的退避复现 OpenAI/Anthropic SDK 的重试行为.

    它们的内置重试计时器忽略请求 signal，因此调用方必须以 ``maxRetries: 0`` 调用 SDK，并用此 helper 包装请求。provider 请求的延迟超过 ``maxRetryDelayMs`` 时立即失败（默认 60 秒）；设为 0 可禁用限制。
    """
    opts = options or {}
    signal = opts.get("signal")
    max_retries = opts.get("maxRetries", 0)
    retries_remaining = max_retries

    while True:
        try:
            # 每次重试都是新请求，因此 X-Stainless-Retry-Count 保持为 0。
            return await request()
        except Exception as error:
            if signal is not None and signal.aborted:
                raise _create_abort_error() from None
            if (
                retries_remaining <= 0
                or not _is_provider_error(error)
                or not _is_retryable_provider_error(error)
            ):
                raise
            status = getattr(error, "status", None)
            no_retry_statuses = opts.get("noRetryStatuses")
            if status is not None and no_retry_statuses and status in no_retry_statuses:
                raise

            retry_index = max_retries - retries_remaining
            retries_remaining -= 1
            await _abortable_sleep(
                _get_retry_delay_ms(error, retry_index, opts.get("maxRetryDelayMs")),
                signal,
            )


@dataclass
class HttpResponse:
    """已读取的响应：状态码、解析后的 body 与原始文本.

    ``json_valid`` 为 False 时表示 body 不是合法 JSON，调用方应改用 ``text``。
    """

    status: int
    body: Any
    text: str
    # body 不是合法 JSON 时为 False。
    json_valid: bool
    status_text: str = ""
    headers: dict[str, str] | None = None

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


async def request(
    method: str,
    url: str,
    *,
    json_body: Any = None,
    form: dict[str, Any] | None = None,
    content: bytes | None = None,
    headers: dict[str, str] | None = None,
    signal: AbortSignal | None = None,
    timeout_ms: float = 30_000,
    transport: httpx.AsyncBaseTransport | None = None,
) -> HttpResponse:
    """发送一次 HTTP 请求，返回状态、解析后的 JSON（如有）和原始文本."""

    async def send() -> HttpResponse:
        async with httpx.AsyncClient(
            timeout=timeout_ms / 1000, transport=transport
        ) as client:
            response = await client.request(
                method,
                url,
                json=json_body if json_body is not None else None,
                data=form,
                content=content,
                headers=headers,
            )
        text = response.text
        try:
            body = response.json()
            json_valid = True
        except ValueError:
            body = None
            json_valid = False
        return HttpResponse(
            response.status_code,
            body,
            text,
            json_valid,
            status_text=response.reason_phrase,
            headers={key.lower(): value for key, value in response.headers.items()},
        )

    if signal is None:
        return await send()
    signal.throw_if_aborted()
    return await race_with_abort_signal(send(), signal)

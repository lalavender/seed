"""provider 重试判断。"""

import asyncio
import math
import random
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from email.utils import parsedate_to_datetime
from typing import Any, NotRequired, TypedDict

from .abort_signal import AbortError, AbortSignal
from .headers import lookup_header

DEFAULT_MAX_RETRY_DELAY_MS = 60_000


class ProviderRetryOptions(TypedDict, total=False):
    maxRetries: int
    maxRetryDelayMs: int
    signal: AbortSignal
    # HTTP statuses that fail at once although the default policy would retry them.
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
    """Mirrors the pinned OpenAI/Anthropic SDK retry policy."""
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
    """Reproduce the OpenAI/Anthropic SDK retry behavior with an interruptible backoff.

    Their built-in retry timers ignore the request signal, so callers must invoke
    the SDK with ``maxRetries: 0`` and wrap the request with this helper.
    Provider-requested delays above ``maxRetryDelayMs`` fail immediately (60
    seconds by default); set it to zero to disable the limit.
    """
    opts = options or {}
    signal = opts.get("signal")
    max_retries = opts.get("maxRetries", 0)
    retries_remaining = max_retries

    while True:
        try:
            # Each retry is a fresh request, so X-Stainless-Retry-Count remains zero.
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
            status = error.status  # type: ignore[attr-defined]
            no_retry_statuses = opts.get("noRetryStatuses")
            if status is not None and no_retry_statuses and status in no_retry_statuses:
                raise

            retry_index = max_retries - retries_remaining
            retries_remaining -= 1
            await _abortable_sleep(
                _get_retry_delay_ms(error, retry_index, opts.get("maxRetryDelayMs")),
                signal,
            )

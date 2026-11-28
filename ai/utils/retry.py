"""通用重试辅助函数。"""

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, NotRequired, TypedDict

from ..types import AssistantMessage
from .abort_signal import AbortSignal

MAX_SAFE_INTEGER = 2**53 - 1


def _build_provider_error_pattern(patterns: Sequence[str]) -> re.Pattern[str]:
    return re.compile("|".join(patterns), re.IGNORECASE)


NON_RETRYABLE_PROVIDER_LIMIT_ERROR_PATTERN = _build_provider_error_pattern(
    [
        # OpenCode Go/free-tier limits returned as 429 JSON error types by OpenCode's
        # Zen API. These are subscription/account limits, not transient throttles.
        "GoUsageLimitError",
        "FreeUsageLimitError",
        # OpenCode Go subscription-limit text asks users to enable available-balance
        # usage after rolling/weekly/monthly limits are reached.
        "Monthly usage limit reached",
        "available balance",
        # Generic quota/budget/billing exhaustion.
        "insufficient_quota",
        "out of budget",
        "quota exceeded",
        "billing",
        # Sign in with ChatGPT: the subscription's shared usage limit, which resets
        # after hours rather than seconds.
        "subscription_sharing_usage_limit_exceeded",
        "subscription_sharing_workplace_individual_usage_limit_exceeded",
        # Zhipu/Z.ai (open.bigmodel.cn) error code 1308: the plan's usage limit is
        # reached, sent as HTTP 429. It resets after hours, not seconds (#11537).
        r'"code"\s*:\s*"?1308(?![0-9])',
    ]
)

RETRYABLE_PROVIDER_ERROR_PATTERN = _build_provider_error_pattern(
    [
        # Generic provider load, HTTP status, and server-side transient failures.
        "overloaded",
        "server_busy",
        "servers are currently busy",
        "currently experiencing high demand",
        "model is at capacity",
        "rate.?limit",
        "too many requests",
        # Status codes must not be part of a longer word or number.
        r"(?<![a-z0-9])(?:429|500|502|503|504|520|524)(?![a-z0-9])",
        "service.?(?:is.?)?(?:temporarily.?)?unavailable",
        "server.?error",
        "internal.?error",
        # Wrapper/provider text for transient upstream failures.
        "provider.?returned.?(?:an.?)?error",
        "exceeded request buffer limit while retrying upstream",
        "unable to forward upstream",
        "upstream.?request.?failed",
        "upstream_stream_read_error",
        "stream was interrupted",
        "http/?2 stream failed",
        # Network, proxy, and fetch transport failures.
        "network.?error",
        "connection.?error",
        "connection.?refused",
        "connection.?lost",
        "connection.?closed",
        "other side closed",
        "fetch failed",
        r"request to \S+ failed, reason:",
        "getaddrinfo",
        r"(?<![a-z0-9_])(?:ECONNRESET|ECONNABORTED|ECONNREFUSED|ETIMEDOUT|EPIPE)(?![a-z0-9_])",
        "connection reset by peer",
        "ENOTFOUND",
        "EAI_AGAIN",
        "upstream.?connect",
        "reset before headers",
        "socket hang up",
        "socket connection was closed",
        "timed? out",
        "timeout",
        "terminated",
        # WebSocket transports can report close/error text instead of HTTP/fetch text.
        "websocket.?closed",
        "websocket.?error",
        "websocket.?connection.?limit.?reached",
        # Premature stream endings from SDKs and transports.
        "ended without",
        "stream ended before message_stop",
        "stream ended before a terminal response event",
        "http2 request did not get a response",
        "stream disconnected before completion",
        "cut short after the reply had begun",
        "pending stream has been canceled",
        # Provider-requested retry delay cap failures should flow through the outer
        # retry policy so callers can surface/abort the backoff (#1123).
        "retry delay",
        # Explicit retry guidance emitted mid-stream by OpenAI Responses and Bedrock.
        "you can retry your request",
        "try your request again",
        "please retry your request",
        # gRPC based providers (e.g. NVIDIA NIM)
        "ResourceExhausted",
        # Sign in with ChatGPT: usage or user data temporarily unavailable.
        "subscription_sharing_usage_unavailable",
        "subscription_sharing_user_unavailable",
    ]
)


class RetryPolicy(TypedDict):
    """Retry policy: bounded attempts with exponential backoff (``baseDelayMs * 2**(attempt-1)``).

    ``maxAgentDelayMs`` caps each computed delay and defaults to 60 seconds.
    """

    enabled: bool
    # Max retry attempts (0 = no retries). The initial call never counts as a retry.
    maxRetries: int
    # Base delay in ms. Per-attempt delay is `baseDelayMs * 2**(attempt-1)` before jitter.
    baseDelayMs: int
    # Optional cap for agent-level retry delays in ms. Defaults to 60 seconds.
    maxAgentDelayMs: NotRequired[int]


DEFAULT_MAX_AGENT_RETRY_DELAY_MS = 60_000


def retry_delay_ms(policy: Mapping[str, Any], attempt: int) -> int:
    delay: int = int(policy["baseDelayMs"]) * 2 ** max(0, attempt - 1)
    safe_delay = min(delay, MAX_SAFE_INTEGER)
    configured_max_delay = policy.get("maxAgentDelayMs")
    max_delay = (
        DEFAULT_MAX_AGENT_RETRY_DELAY_MS
        if configured_max_delay is None
        else int(configured_max_delay)
    )
    return min(safe_delay, max_delay)


class RetryCallbacks(TypedDict, total=False):
    """Optional callbacks emitted by :func:`retryAssistantCall` around each retry."""

    # Emitted before the backoff sleep of each retry attempt (1-indexed).
    onRetryScheduled: Callable[[int, int, int, str], Any]
    # Emitted after the backoff sleep, immediately before the retried call starts.
    onRetryAttemptStart: Callable[[], Any]
    # Emitted once when the loop ends: success if a later call completed normally.
    onRetryFinished: Callable[..., Any]


class RetrySleepAbortError(Exception):
    def __init__(self) -> None:
        super().__init__("Aborted")


async def _sleep(ms: float, signal: AbortSignal | None = None) -> None:
    if signal is not None and signal.aborted:
        raise RetrySleepAbortError()
    task = asyncio.ensure_future(asyncio.sleep(ms / 1000))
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
        raise RetrySleepAbortError()
    finally:
        if signal is not None:
            signal.remove_event_listener("abort", on_abort)


async def _maybe_await(value: Any) -> Any:
    if isinstance(value, Awaitable):
        return await value
    return value


async def retry_assistant_call(
    produce: Callable[[], Awaitable[AssistantMessage]],
    policy: RetryPolicy | None,
    signal: AbortSignal | None,
    callbacks: RetryCallbacks | None = None,
) -> AssistantMessage:
    """Run a single assistant-producing call with bounded retry on transient errors.

    A successful response is returned immediately. Aborts are terminal and never
    retried, but reported as unsuccessful if they happen after a retry was
    scheduled. Non-retryable errors (per :func:`isRetryableAssistantError`,
    including quota/billing exhaustion) are returned immediately. Otherwise the
    call is retried up to ``maxRetries`` times with exponential backoff.
    """
    max_attempts = policy["maxRetries"] if policy and policy.get("enabled") else 0
    callbacks = callbacks or {}

    attempt = 0
    last_retry: tuple[int, str] | None = None
    while True:
        response = await produce()

        # Abort: terminal but not successful. Never retry an aborted message.
        if response["stopReason"] == "aborted":
            if last_retry is not None:
                await _finish(callbacks, False, last_retry[0])
            return response

        # Success: non-error, non-abort responses return as-is.
        if response["stopReason"] != "error":
            if last_retry is not None:
                await _finish(callbacks, True, last_retry[0])
            return response

        # Non-retryable, or budget exhausted: return the final error message.
        if attempt >= max_attempts or not is_retryable_assistant_error(response):
            if last_retry is not None:
                await _finish(
                    callbacks, False, last_retry[0], response.get("errorMessage")
                )
            return response

        attempt += 1
        last_retry = (attempt, response.get("errorMessage") or "Unknown error")
        delay_ms = retry_delay_ms(policy or {}, attempt)
        scheduled = callbacks.get("onRetryScheduled")
        if scheduled is not None:
            await _maybe_await(
                scheduled(attempt, max_attempts, delay_ms, last_retry[1])
            )

        # Normalize aborts during retry backoff to the same AssistantMessage shape as
        # provider stream aborts, so callers do not need to care when cancellation happened.
        try:
            await _sleep(delay_ms, signal)
        except RetrySleepAbortError:
            await _finish(callbacks, False, attempt, last_retry[1])
            rest = {
                key: value for key, value in response.items() if key != "errorMessage"
            }
            rest["stopReason"] = "aborted"
            return rest  # type: ignore[return-value]
        except Exception:
            await _finish(callbacks, False, attempt, last_retry[1])
            raise
        started = callbacks.get("onRetryAttemptStart")
        if started is not None:
            await _maybe_await(started())
        # The next loop iteration produces again with the retry budget reduced only
        # by the attempt counter above.


def is_retryable_assistant_error(message: AssistantMessage) -> bool:
    """Whether a failed assistant message looks like a transient provider or transport error.

    This does not implement retry policy: callers handle context overflow first,
    then apply their own retry budget, backoff, and reporting.
    """
    if message["stopReason"] != "error" or not message.get("errorMessage"):
        return False
    error_message = message.get("errorMessage") or ""
    if NON_RETRYABLE_PROVIDER_LIMIT_ERROR_PATTERN.search(error_message):
        return False
    return bool(RETRYABLE_PROVIDER_ERROR_PATTERN.search(error_message))


async def _finish(
    callbacks: RetryCallbacks, success: bool, attempt: int, error: str | None = None
) -> None:
    finished = callbacks.get("onRetryFinished")
    if finished is None:
        return
    if error is None:
        await _maybe_await(finished(success, attempt))
    else:
        await _maybe_await(finished(success, attempt, error))

"""OAuth 设备码轮询流程。"""

import asyncio
import math
from collections.abc import Awaitable, Callable
from typing import Any, Literal, NotRequired, TypedDict

from ...utils.abort_signal import AbortSignal
from ...utils.clock import now_ms

CANCEL_MESSAGE = "Login cancelled"
TIMEOUT_MESSAGE = "Device flow timed out"
SLOW_DOWN_TIMEOUT_MESSAGE = (
    "Device flow timed out after one or more slow_down responses. This is often caused by clock "
    "drift in WSL or VM environments. Please sync or restart the VM clock and try again."
)
MINIMUM_INTERVAL_MS = 1000
# RFC 8628 section 3.2: if the authorization server omits `interval`, use 5 seconds.
DEFAULT_POLL_INTERVAL_SECONDS = 5
# RFC 8628 section 3.5: `slow_down` means the polling interval must increase by 5 seconds.
SLOW_DOWN_INTERVAL_INCREMENT_MS = 5000


class PendingResult(TypedDict):
    status: Literal["pending"]


class SlowDownResult(TypedDict):
    status: Literal["slow_down"]
    intervalSeconds: NotRequired[float]


class FailedResult(TypedDict):
    status: Literal["failed"]
    message: str


class CompleteResult[T](TypedDict):
    status: Literal["complete"]
    value: T


type OAuthDeviceCodeIncompletePollResult = PendingResult | SlowDownResult | FailedResult
type OAuthDeviceCodePollResult[T] = (
    OAuthDeviceCodeIncompletePollResult | CompleteResult[T]
)


class OAuthDeviceCodePollOptions[T](TypedDict):
    poll: Callable[[], Awaitable[OAuthDeviceCodePollResult[T]]]
    signal: AbortSignal
    intervalSeconds: NotRequired[float]
    expiresInSeconds: NotRequired[float]
    waitBeforeFirstPoll: NotRequired[bool]


def abortable_sleep(
    ms: float, signal: AbortSignal, cancel_message: str
) -> Awaitable[None]:
    """Sleep until ``ms`` elapses or the signal aborts; abort raises ``cancelMessage``."""

    async def wait() -> None:
        if signal.aborted:
            raise RuntimeError(cancel_message)

        task = asyncio.ensure_future(asyncio.sleep(max(0, ms) / 1000))
        loop = asyncio.get_running_loop()
        aborted = loop.create_future()

        def on_abort() -> None:
            if not aborted.done():
                aborted.set_result(None)

        signal.add_event_listener("abort", on_abort, once=True)
        try:
            done, _pending = await asyncio.wait(
                {task, aborted}, return_when=asyncio.FIRST_COMPLETED
            )
            if task in done:
                task.result()
                return
            task.cancel()
            raise RuntimeError(cancel_message)
        finally:
            signal.remove_event_listener("abort", on_abort)

    return wait()


async def poll_o_auth_device_code_flow[T](options: OAuthDeviceCodePollOptions[T]) -> T:
    expires_in_seconds = options.get("expiresInSeconds")
    deadline = (
        now_ms() + expires_in_seconds * 1000
        if isinstance(expires_in_seconds, (int, float))
        else float("inf")
    )
    interval_ms = max(
        MINIMUM_INTERVAL_MS,
        int((options.get("intervalSeconds") or DEFAULT_POLL_INTERVAL_SECONDS) * 1000),
    )
    signal = options["signal"]

    slow_down_responses = 0
    if options.get("waitBeforeFirstPoll"):
        remaining_ms = deadline - now_ms()
        if remaining_ms > 0:
            await abortable_sleep(
                min(interval_ms, remaining_ms), signal, CANCEL_MESSAGE
            )

    while now_ms() < deadline:
        if signal.aborted:
            raise RuntimeError(CANCEL_MESSAGE)

        result: Any = await options["poll"]()
        if result["status"] == "complete":
            return result["value"]  # type: ignore[no-any-return]
        if result["status"] == "failed":
            raise RuntimeError(result["message"])
        if result["status"] == "slow_down":
            slow_down_responses += 1
            # Use the server-provided interval when given (GitHub reports the new
            # required minimum in `interval`); otherwise apply RFC 8628 section
            # 3.5 and increase by 5 seconds.
            server_interval = result.get("intervalSeconds")
            if (
                isinstance(server_interval, (int, float))
                and math.isfinite(server_interval)
                and server_interval > 0
            ):
                interval_ms = max(MINIMUM_INTERVAL_MS, int(server_interval * 1000))
            else:
                interval_ms = max(
                    MINIMUM_INTERVAL_MS, interval_ms + SLOW_DOWN_INTERVAL_INCREMENT_MS
                )

        remaining_ms = deadline - now_ms()
        if remaining_ms <= 0:
            break

        await abortable_sleep(min(interval_ms, remaining_ms), signal, CANCEL_MESSAGE)

    raise RuntimeError(
        SLOW_DOWN_TIMEOUT_MESSAGE if slow_down_responses > 0 else TIMEOUT_MESSAGE
    )

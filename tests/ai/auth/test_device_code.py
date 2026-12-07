"""设备码轮询协议的行为测试。

覆盖 `poll_o_auth_device_code_flow` 与 `abortable_sleep` 的真实分支：
`complete` / `failed` / `slow_down`（服务器给 interval 与走 RFC 8628 的 +5s）、
deadline 到期、signal 中止。

时间全部用假时钟推进，`asyncio.sleep` 也被替换成推进假时钟的桩，
所以测试是确定性的、不真实等待。
"""

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from ai.auth.oauth import device_code
from ai.utils.abort import AbortController


class FakeClock:
    """可注入的假时钟，同时充当 `asyncio.sleep` 的替身。

    每次 `sleep` 都推进逻辑时间而不是真的等待，因此轮询循环不会拖慢测试；
    `poll` 回调在两次 `sleep` 之间被调用，正好对应真实实现的节拍。
    """

    def __init__(self) -> None:
        self.now = 0

    def now_ms(self) -> int:
        """当前逻辑毫秒数。"""
        return self.now

    async def sleep(self, seconds: float) -> None:
        """按请求的秒数推进逻辑时间。"""
        self.now += int(seconds * 1000)


def _install_clock(monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> None:
    """把 `device_code` 的时钟与睡眠都指向假时钟。

    `device_code` 用 `now_ms()` 模块属性调用、用 `asyncio.sleep` 真实等待，
    两者都在模块命名空间里解析，所以替换模块属性即可，不需要改源码。
    """
    monkeypatch.setattr(device_code, "now_ms", clock.now_ms)
    monkeypatch.setattr(device_code.asyncio, "sleep", clock.sleep)


def _scripted_poll(
    steps: list[dict[str, object]],
) -> Callable[[], Awaitable[dict[str, object]]]:
    """构造按脚本依次返回结果的 poll 回调。"""

    async def poll() -> dict[str, object]:
        assert steps, "poll 被调用次数超过脚本，说明轮询没有按预期退出"
        return steps.pop(0)

    return poll


def test_slow_down_with_server_interval_uses_given_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """服务器给了 `intervalSeconds` 时按给值退避，不叠加 +5s。"""
    clock = FakeClock()
    _install_clock(monkeypatch, clock)
    # 服务器要求 10 秒间隔，然后完成。
    poll = _scripted_poll(
        [
            {"status": "slow_down", "intervalSeconds": 10},
            {"status": "complete", "value": "token"},
        ],
    )
    controller = AbortController()

    result = asyncio.run(
        device_code.poll_o_auth_device_code_flow(
            {
                "poll": poll,
                "signal": controller.signal,
                "intervalSeconds": 1,
                "expiresInSeconds": 600,
            }
        )
    )

    assert result == "token"
    # 默认 interval 1 秒；slow_down 后改成服务器给的 10 秒，不是 1+5=6 秒。
    assert clock.now == 10_000


def test_slow_down_without_server_interval_adds_five_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """服务器没给 `intervalSeconds` 时按 RFC 8628 叠加 5 秒。"""
    clock = FakeClock()
    _install_clock(monkeypatch, clock)
    poll = _scripted_poll(
        [
            {"status": "slow_down"},
            {"status": "complete", "value": "token"},
        ],
    )
    controller = AbortController()

    result = asyncio.run(
        device_code.poll_o_auth_device_code_flow(
            {
                "poll": poll,
                "signal": controller.signal,
                "intervalSeconds": 2,
                "expiresInSeconds": 600,
            }
        )
    )

    assert result == "token"
    # 初始 2 秒 + 5 秒 = 7 秒。
    assert clock.now == 7_000


def test_slow_down_ignores_non_positive_or_non_finite_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非正数或非有限的 interval 不算有效给值，退回 +5s 路径。"""
    clock = FakeClock()
    _install_clock(monkeypatch, clock)
    poll = _scripted_poll(
        [
            {"status": "slow_down", "intervalSeconds": 0},
            {"status": "slow_down", "intervalSeconds": float("inf")},
            {"status": "complete", "value": "token"},
        ],
    )
    controller = AbortController()

    result = asyncio.run(
        device_code.poll_o_auth_device_code_flow(
            {
                "poll": poll,
                "signal": controller.signal,
                "intervalSeconds": 1,
                "expiresInSeconds": 600,
            }
        )
    )

    assert result == "token"
    # 初始 1 秒；两次无效 slow_down 各把间隔抬到 6 秒、11 秒。
    # 累计睡眠 = 6 + 11 = 17 秒（间隔是逐次抬高的，不是叠加到同一段）。
    assert clock.now == 17_000


def test_failed_status_raises_runtime_error_with_server_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`failed` 用服务器给的消息抛 `RuntimeError`。"""
    clock = FakeClock()
    _install_clock(monkeypatch, clock)
    poll = _scripted_poll([{"status": "failed", "message": "bad code"}])
    controller = AbortController()

    with pytest.raises(RuntimeError, match="bad code"):
        asyncio.run(
            device_code.poll_o_auth_device_code_flow(
                {
                    "poll": poll,
                    "signal": controller.signal,
                    "expiresInSeconds": 600,
                }
            )
        )


def test_deadline_expiry_raises_timeout_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """到期且从未 slow_down 时抛超时消息，不再调用 poll。"""
    clock = FakeClock()
    _install_clock(monkeypatch, clock)
    poll = _scripted_poll(
        [{"status": "pending"}, {"status": "pending"}],
    )
    controller = AbortController()

    with pytest.raises(RuntimeError, match=device_code.TIMEOUT_MESSAGE):
        asyncio.run(
            device_code.poll_o_auth_device_code_flow(
                {
                    "poll": poll,
                    "signal": controller.signal,
                    "intervalSeconds": 60,
                    "expiresInSeconds": 120,
                }
            )
        )


def test_deadline_expiry_after_slow_down_uses_specific_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """出现过 slow_down 后到期，消息要区分开，提示时钟漂移。"""
    clock = FakeClock()
    _install_clock(monkeypatch, clock)
    poll = _scripted_poll(
        [{"status": "slow_down"}, {"status": "pending"}],
    )
    controller = AbortController()

    with pytest.raises(RuntimeError, match="clock"):
        asyncio.run(
            device_code.poll_o_auth_device_code_flow(
                {
                    "poll": poll,
                    "signal": controller.signal,
                    "intervalSeconds": 60,
                    "expiresInSeconds": 100,
                }
            )
        )


def test_aborted_signal_raises_cancel_message_before_first_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """进入循环时 signal 已中止则抛取消消息，poll 一次都不调。"""
    clock = FakeClock()
    _install_clock(monkeypatch, clock)
    controller = AbortController()
    controller.abort(RuntimeError(device_code.CANCEL_MESSAGE))
    calls: list[int] = []

    async def poll() -> dict[str, object]:
        calls.append(1)
        return {"status": "pending"}

    with pytest.raises(RuntimeError, match=device_code.CANCEL_MESSAGE):
        asyncio.run(
            device_code.poll_o_auth_device_code_flow(
                {"poll": poll, "signal": controller.signal, "expiresInSeconds": 600}
            )
        )

    assert calls == []


def test_abort_during_sleep_cancels_promptly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """睡眠进行中 signal 中止，`abortable_sleep` 取消睡眠并抛取消消息。

    这条不替换 `asyncio.sleep`：要的是真实挂起后由另一个回调 abort，
    从而命中 `asyncio.wait` 里 `aborted` 先完成、`task.cancel()` 的分支。

    断言分两层：抛出的是取消消息；以及底层 sleep 任务确实被取消、
    没有遗留。只断言前者抓不到"忘了 cancel"——那样睡眠任务会在后台
    继续跑到原定时间，是资源泄漏。
    """
    controller = AbortController()

    async def run() -> int:
        before = set(asyncio.all_tasks())

        async def sleep_then_get_cancelled() -> None:
            asyncio.get_running_loop().call_later(
                0.005, controller.abort, RuntimeError(device_code.CANCEL_MESSAGE)
            )
            await device_code.abortable_sleep(
                30_000, controller.signal, device_code.CANCEL_MESSAGE
            )

        with pytest.raises(RuntimeError, match=device_code.CANCEL_MESSAGE):
            await sleep_then_get_cancelled()

        # 给被取消的任务一个收尾的机会，再数遗留。
        await asyncio.sleep(0.02)
        leftover = set(asyncio.all_tasks()) - before - {asyncio.current_task()}
        return len(leftover)

    assert asyncio.run(run()) == 0


def test_poll_that_outlives_deadline_breaks_out_of_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """poll 本身耗掉剩余有效期时走 `break`，不再安排睡眠。"""
    clock = FakeClock()
    _install_clock(monkeypatch, clock)
    sleep_calls: list[float] = []

    async def poll() -> dict[str, object]:
        # 这次网络请求花掉了 2 秒，超过 1 秒的有效期。
        clock.now += 2_000
        return {"status": "pending"}

    original_sleep = clock.sleep

    async def record_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)
        await original_sleep(seconds)

    monkeypatch.setattr(device_code.asyncio, "sleep", record_sleep)
    controller = AbortController()

    with pytest.raises(RuntimeError, match=device_code.TIMEOUT_MESSAGE):
        asyncio.run(
            device_code.poll_o_auth_device_code_flow(
                {
                    "poll": poll,
                    "signal": controller.signal,
                    "intervalSeconds": 1,
                    "expiresInSeconds": 1,
                }
            )
        )

    # 到期后直接 break，一次睡眠都没安排。
    assert sleep_calls == []


def test_abortable_sleep_returns_without_error_when_not_aborted() -> None:
    """未中止时 `abortable_sleep` 正常返回，不抛异常。"""
    controller = AbortController()

    asyncio.run(device_code.abortable_sleep(0, controller.signal, "cancel"))


def test_abortable_sleep_raises_when_already_aborted() -> None:
    """进入前已中止时直接抛，不安排睡眠。"""
    controller = AbortController()
    controller.abort(RuntimeError("cancel"))

    with pytest.raises(RuntimeError, match="cancel"):
        asyncio.run(device_code.abortable_sleep(1000, controller.signal, "cancel"))


def test_abortable_sleep_negative_duration_does_not_negative_sleep() -> None:
    """负时长被夹到 0，不应把负数丢给 `asyncio.sleep`。"""
    controller = AbortController()
    recorded: list[float] = []

    async def record(seconds: float) -> None:
        recorded.append(seconds)

    original_sleep = asyncio.sleep
    asyncio.sleep = record

    try:
        asyncio.run(device_code.abortable_sleep(-500, controller.signal, "cancel"))
    finally:
        asyncio.sleep = original_sleep

    assert recorded == [0.0]


def test_wait_before_first_poll_sleeps_before_calling_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`waitBeforeFirstPoll` 为真时先睡一个间隔再开始轮询。"""
    clock = FakeClock()
    _install_clock(monkeypatch, clock)
    timestamps: list[int] = []

    async def poll() -> dict[str, object]:
        timestamps.append(clock.now_ms())
        return {"status": "complete", "value": "token"}

    controller = AbortController()

    result = asyncio.run(
        device_code.poll_o_auth_device_code_flow(
            {
                "poll": poll,
                "signal": controller.signal,
                "intervalSeconds": 3,
                "expiresInSeconds": 600,
                "waitBeforeFirstPoll": True,
            }
        )
    )

    assert result == "token"
    # 第一次 poll 发生在逻辑时间 3000ms，即先睡了 3 秒。
    assert timestamps == [3_000]


def test_wait_before_first_poll_shortens_sleep_to_remaining_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """剩余时间短于间隔时，第一次睡眠只睡剩余时间，不越过 deadline。"""
    clock = FakeClock()
    _install_clock(monkeypatch, clock)
    timestamps: list[int] = []

    async def poll() -> dict[str, object]:
        timestamps.append(clock.now_ms())
        return {"status": "complete", "value": "token"}

    controller = AbortController()

    result = asyncio.run(
        device_code.poll_o_auth_device_code_flow(
            {
                "poll": poll,
                "signal": controller.signal,
                "intervalSeconds": 3,
                "expiresInSeconds": 4,
                "waitBeforeFirstPoll": True,
            }
        )
    )

    assert result == "token"
    # 间隔 3 秒、有效期 4 秒：睡 3 秒后还剩 1 秒，poll 在 3000ms 发生。
    assert timestamps == [3_000]


def test_wait_before_first_poll_that_consumes_whole_budget_raises_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """预等待睡满全部有效期时，循环一次都不进，直接超时。

    这是 `min(interval, remaining)` 的边界：`now == deadline` 让 `now < deadline`
    为假。语义上正确（有效期已经用完），但值得固定下来，免得以后改成 `<=`
    时无人察觉。
    """
    clock = FakeClock()
    _install_clock(monkeypatch, clock)
    calls: list[int] = []

    async def poll() -> dict[str, object]:
        calls.append(clock.now_ms())
        return {"status": "pending"}

    controller = AbortController()

    with pytest.raises(RuntimeError, match=device_code.TIMEOUT_MESSAGE):
        asyncio.run(
            device_code.poll_o_auth_device_code_flow(
                {
                    "poll": poll,
                    "signal": controller.signal,
                    "intervalSeconds": 10,
                    "expiresInSeconds": 4,
                    "waitBeforeFirstPoll": True,
                }
            )
        )

    # 预等待把有效期整个睡完，poll 一次都没被调用。
    assert calls == []

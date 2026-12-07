"""OAuth 本地回调服务器测试（issue #2 需求 4）。

``ai/auth/oauth/http/callback_server.py`` 是六个 OAuth provider 共用的浏览器
登录底座：在本机开回环监听、解析 provider 重定向、带超时与手动输入回落。

所有测试都用 ``port=0`` 让内核分配端口，不绑定固定端口——否则并行跑会撞。
不写 ``time.sleep`` 真等，超时/中止都用事件循环调度。
"""

import asyncio
from typing import Any

import httpx
import pytest

from ai.auth.oauth.http.callback_server import (
    OAuthCallbackServer,
    OAuthCallbackServerOptions,
    start_o_auth_callback_server,
    wait_for_callback_or_manual_input,
)
from ai.utils.abort import AbortController

HOST = "127.0.0.1"
PATH = "/callback"

# 单条网络往返的硬上限：卡住时给出失败而不是让整个会话挂死。
ROUND_TRIP_TIMEOUT = 5.0


async def _complete(code: str) -> str:
    """把收到的 code 换成一个可断言的 token。"""
    return f"token-{code}"


def _options(
    *,
    host: str = HOST,
    path: str = PATH,
    complete: Any = None,
    state: str | None = None,
    timeout_ms: int | None = None,
    signal: Any = None,
    provider_name: str = "Probe",
) -> OAuthCallbackServerOptions[str]:
    return OAuthCallbackServerOptions[str](
        provider_name=provider_name,
        host=host,
        port=0,
        path=path,
        complete=complete or _complete,
        state=state,
        timeout_ms=timeout_ms,
        signal=signal,
    )


async def _start(**kwargs: Any) -> OAuthCallbackServer[str]:
    return await start_o_auth_callback_server(_options(**kwargs))


async def _get(url: str) -> httpx.Response:
    async with httpx.AsyncClient(timeout=ROUND_TRIP_TIMEOUT) as client:
        return await client.get(url)


async def _fire(url: str) -> httpx.Response:
    """发一次回调请求，返回响应供断言状态码。"""
    return await _get(url)


def _bound_port(server: OAuthCallbackServer[Any]) -> int:
    """从 redirect_uri 里取出内核实际分配的端口。"""
    return int(server.redirect_uri.rsplit(":", 1)[1].split("/")[0])


def test_redirect_uri_uses_ephemeral_port_and_configured_path() -> None:
    async def run() -> None:
        server = await _start()
        try:
            port = _bound_port(server)
            # port=0 交给内核分配，拿到的一定不是 0。
            assert port != 0
            assert server.redirect_uri == f"http://{HOST}:{port}{PATH}"
        finally:
            server.close()

    asyncio.run(run())


def test_ipv6_host_is_bracketed_in_redirect_uri() -> None:
    async def run() -> None:
        server = await _start(host="::1")
        try:
            assert server.redirect_uri.startswith("http://[::1]:")
            assert server.redirect_uri.endswith(PATH)
        finally:
            server.close()

    asyncio.run(run())


def test_normal_callback_returns_completed_value() -> None:
    async def run() -> None:
        server = await _start()
        try:
            response = await asyncio.gather(
                _fire(server.redirect_uri + "?code=abc"),
                server.wait(),
            )
            assert response[1] == "token-abc"
            assert response[0].status_code == 200
        finally:
            server.close()

    asyncio.run(run())


def test_state_mismatch_rejects_and_does_not_complete() -> None:
    async def run() -> None:
        server = await _start(state="expected-state")
        try:
            response = await _fire(server.redirect_uri + "?code=abc&state=wrong")
            assert response.status_code == 400
            assert "State mismatch" in response.text
        finally:
            server.cancel()
            await asyncio.wait_for(server.wait(), ROUND_TRIP_TIMEOUT)
            server.close()

    asyncio.run(run())


def test_state_match_is_accepted() -> None:
    async def run() -> None:
        server = await _start(state="ok-state")
        try:
            response, value = await asyncio.gather(
                _fire(server.redirect_uri + "?code=abc&state=ok-state"),
                server.wait(),
            )
            assert response.status_code == 200
            assert value == "token-abc"
        finally:
            server.close()

    asyncio.run(run())


def test_unknown_route_returns_404() -> None:
    async def run() -> None:
        server = await _start()
        try:
            url = server.redirect_uri.replace(PATH, "/somewhere-else")
            response = await _fire(url)
            assert response.status_code == 404
            assert "Callback route not found" in response.text
        finally:
            server.cancel()
            await asyncio.wait_for(server.wait(), ROUND_TRIP_TIMEOUT)
            server.close()

    asyncio.run(run())


def test_missing_code_returns_400_and_keeps_waiting() -> None:
    async def run() -> None:
        server = await _start()
        try:
            response = await _fire(server.redirect_uri + "?state=x")
            assert response.status_code == 400
            assert "Missing authorization code" in response.text
        finally:
            server.cancel()
            await asyncio.wait_for(server.wait(), ROUND_TRIP_TIMEOUT)
            server.close()

    asyncio.run(run())


def test_second_callback_after_completion_returns_409() -> None:
    async def run() -> None:
        server = await _start()
        try:
            first = await asyncio.gather(
                _fire(server.redirect_uri + "?code=first"),
                server.wait(),
            )
            assert first[1] == "token-first"
            second = await _fire(server.redirect_uri + "?code=second")
            assert second.status_code == 409
            assert "already been handled" in second.text
        finally:
            server.close()

    asyncio.run(run())


def test_error_query_rejects_login_with_description() -> None:
    async def run() -> None:
        server = await _start(provider_name="Probe")
        try:
            response = await asyncio.gather(
                _fire(server.redirect_uri + "?error=denied&error_description=nope"),
                server.wait(),
                return_exceptions=True,
            )
            assert response[0].status_code == 400
            assert isinstance(response[1], RuntimeError)
            assert "Probe authorization failed: nope" in str(response[1])
        finally:
            server.close()

    asyncio.run(run())


def test_error_query_without_description_falls_back_to_error_code() -> None:
    async def run() -> None:
        server = await _start(provider_name="Probe")
        try:
            response, outcome = await asyncio.gather(
                _fire(server.redirect_uri + "?error=denied"),
                server.wait(),
                return_exceptions=True,
            )
            assert response.status_code == 400
            assert isinstance(outcome, RuntimeError)
            assert "authorization failed: denied" in str(outcome)
        finally:
            server.close()

    asyncio.run(run())


def test_complete_failure_returns_502_and_propagates() -> None:
    async def run() -> None:
        async def failing_complete(code: str) -> str:
            raise RuntimeError(f"exchange failed for {code}")

        server = await _start(complete=failing_complete)
        try:
            response, outcome = await asyncio.gather(
                _fire(server.redirect_uri + "?code=abc"),
                server.wait(),
                return_exceptions=True,
            )
            assert response.status_code == 502
            assert isinstance(outcome, RuntimeError)
            assert "exchange failed for abc" in str(outcome)
        finally:
            server.close()

    asyncio.run(run())


def test_timeout_fires_when_no_callback_arrives() -> None:
    async def run() -> None:
        server = await _start(timeout_ms=150)
        try:
            with pytest.raises(RuntimeError, match="sign-in timed out"):
                await asyncio.wait_for(server.wait(), ROUND_TRIP_TIMEOUT)
        finally:
            server.close()

    asyncio.run(run())


def test_timeout_is_cancelled_once_callback_arrives() -> None:
    async def run() -> None:
        server = await _start(timeout_ms=10_000)
        try:
            response, value = await asyncio.gather(
                _fire(server.redirect_uri + "?code=fast"),
                server.wait(),
            )
            assert value == "token-fast"
            assert response.status_code == 200
            # 计时器必须被取消，不能留一个到点后抛错的定时器。
            await asyncio.wait_for(asyncio.sleep(0), ROUND_TRIP_TIMEOUT)
        finally:
            server.close()

    asyncio.run(run())


def test_close_settles_wait_with_error() -> None:
    async def run() -> None:
        server = await _start()
        server.close()
        with pytest.raises(RuntimeError, match="closed"):
            await asyncio.wait_for(server.wait(), ROUND_TRIP_TIMEOUT)

    asyncio.run(run())


def test_cancel_settles_wait_with_none_when_not_claimed() -> None:
    async def run() -> None:
        server = await _start()
        try:
            server.cancel()
            assert await asyncio.wait_for(server.wait(), ROUND_TRIP_TIMEOUT) is None
        finally:
            server.close()

    asyncio.run(run())


def test_abort_before_start_is_rejected() -> None:
    controller = AbortController()
    controller.abort()

    async def run() -> None:
        with pytest.raises(RuntimeError, match="Login cancelled"):
            await _start(signal=controller.signal)

    asyncio.run(run())


def test_abort_while_waiting_settles_with_error() -> None:
    controller = AbortController()

    async def run() -> None:
        server = await _start(signal=controller.signal)
        try:
            loop = asyncio.get_running_loop()
            loop.call_later(0.01, controller.abort)
            with pytest.raises(RuntimeError, match="Login cancelled"):
                await asyncio.wait_for(server.wait(), ROUND_TRIP_TIMEOUT)
        finally:
            server.close()

    asyncio.run(run())


def test_abort_listener_is_removed_after_completion() -> None:
    controller = AbortController()

    async def run() -> None:
        server = await _start(signal=controller.signal)
        try:
            await asyncio.gather(
                _fire(server.redirect_uri + "?code=abc"), server.wait()
            )
        finally:
            server.close()
        # 已经完成后再 abort 不应再发一次错误（监听器已摘除）。
        controller.abort()

    asyncio.run(run())


class _ManualPromptInteraction:
    """只回答手动 code 提示的交互桩；``hold`` 为真时挂住不返回。"""

    def __init__(self, value: str = "manual-code", hold: bool = False) -> None:
        self.value = value
        self.hold = hold
        self.prompts: list[Any] = []
        self.signal = AbortController().signal

    async def prompt(self, prompt: Any) -> str:
        self.prompts.append(prompt)
        if self.hold:
            await asyncio.sleep(3600)
        return self.value

    def notify(self, _event: Any) -> None:
        pass


def test_manual_input_fallback_when_no_callback() -> None:
    async def run() -> None:
        server = await _start()
        interaction = _ManualPromptInteraction("pasted-code")
        try:
            outcome = await asyncio.wait_for(
                wait_for_callback_or_manual_input(
                    interaction, server, {"message": "paste", "placeholder": "code"}
                ),
                ROUND_TRIP_TIMEOUT,
            )
            assert outcome == {"type": "manual", "input": "pasted-code"}
            assert interaction.prompts[0]["type"] == "manual_code"
        finally:
            server.close()

    asyncio.run(run())


def test_manual_input_without_callback_server() -> None:
    async def run() -> None:
        interaction = _ManualPromptInteraction("only-manual")
        outcome = await asyncio.wait_for(
            wait_for_callback_or_manual_input(
                interaction, None, {"message": "paste", "placeholder": "code"}
            ),
            ROUND_TRIP_TIMEOUT,
        )
        assert outcome == {"type": "manual", "input": "only-manual"}

    asyncio.run(run())


def test_callback_wins_over_hanging_manual_prompt() -> None:
    """竞速核心：回调先到时，挂住的手动提示必须被取消而不是一直等。"""

    async def run() -> None:
        server = await _start()
        interaction = _ManualPromptInteraction(hold=True)
        try:
            callback_task = asyncio.create_task(server.wait())
            gather_task = asyncio.create_task(
                wait_for_callback_or_manual_input(
                    interaction, server, {"message": "paste", "placeholder": "code"}
                )
            )
            # 让手动提示先挂住，再送回调。
            await asyncio.sleep(0.01)
            assert not gather_task.done()
            await _fire(server.redirect_uri + "?code=winner")
            outcome = await asyncio.wait_for(gather_task, ROUND_TRIP_TIMEOUT)
            assert outcome == {"type": "callback", "value": "token-winner"}
            assert await asyncio.wait_for(callback_task, ROUND_TRIP_TIMEOUT) == (
                "token-winner"
            )
            # 挂住的手动提示必须已被取消，不能残留一个占着事件循环的任务。
            leftover = [
                task
                for task in asyncio.all_tasks()
                if task is not asyncio.current_task() and not task.done()
            ]
            assert leftover == []
        finally:
            server.close()

    asyncio.run(run())


def test_manual_prompt_error_is_reraised_and_cancels_callback() -> None:
    class _FailingInteraction(_ManualPromptInteraction):
        async def prompt(self, prompt: Any) -> str:
            self.prompts.append(prompt)
            raise RuntimeError("prompt aborted")

    async def run() -> None:
        server = await _start()
        interaction = _FailingInteraction()
        try:
            with pytest.raises(RuntimeError, match="prompt aborted"):
                await asyncio.wait_for(
                    wait_for_callback_or_manual_input(
                        interaction, server, {"message": "m", "placeholder": "p"}
                    ),
                    ROUND_TRIP_TIMEOUT,
                )
            # 提示失败后回调应被取消，等待方拿到 None。
            assert await asyncio.wait_for(server.wait(), ROUND_TRIP_TIMEOUT) is None
        finally:
            server.close()

    asyncio.run(run())


def test_concurrent_servers_do_not_collide_on_port() -> None:
    """port=0 下并行起两个服务器必须各拿各的端口。"""

    async def run() -> None:
        first = await _start()
        second = await _start()
        try:
            assert _bound_port(first) != _bound_port(second)
            results = await asyncio.gather(
                asyncio.gather(_fire(first.redirect_uri + "?code=one"), first.wait()),
                asyncio.gather(_fire(second.redirect_uri + "?code=two"), second.wait()),
            )
            assert results[0][1] == "token-one"
            assert results[1][1] == "token-two"
        finally:
            first.close()
            second.close()

    asyncio.run(run())

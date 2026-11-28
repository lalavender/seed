"""基于浏览器的 OAuth 流程使用的本地回环 HTTP 服务器。"""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlsplit

from ...utils.abort_signal import AbortController, AbortSignal
from ...utils.oauth_page import oauth_error_html, oauth_success_html
from ..types import AuthManualCodePrompt, ProviderAuthInteraction


@dataclass
class OAuthCallbackServerOptions[T]:
    # Provider name used on the browser page, for example `OpenAI`.
    provider_name: str
    # Address to listen on.
    host: str
    # Port to listen on; 0 picks a free port.
    port: int
    path: str
    # Finishes the sign-in with the received code before the browser page is sent,
    # so the page can show exchange failures. Pass an identity function to
    # exchange the code later.
    complete: Callable[[str], Awaitable[T]]
    # Host in `redirectUri` when it differs from `host`, for example `localhost`.
    redirect_host: str | None = None
    # Expected `state` parameter. Omit when the provider does not send one.
    state: str | None = None
    signal: AbortSignal | None = None
    timeout_ms: int | None = None


class OAuthCallbackServer[T]:
    """A started callback server.

    ``wait()`` resolves with the result of ``complete``, or None after
    ``cancel()``. It raises when the provider redirects with an error,
    ``complete`` fails, the signal aborts, or the timeout elapses.
    """

    redirect_uri: str

    def __init__(
        self,
        redirect_uri: str,
        wait: Callable[[], Awaitable[T | None]],
        cancel: Callable[[], None],
        close: Callable[[], None],
    ) -> None:
        self.redirect_uri = redirect_uri
        self._wait = wait
        self._cancel = cancel
        self._close = close

    async def wait(self) -> T | None:
        return await self._wait()

    def cancel(self) -> None:
        """Stop waiting for the browser unless a callback is already being completed."""
        self._cancel()

    def close(self) -> None:
        self._close()


async def start_o_auth_callback_server[T](
    options: OAuthCallbackServerOptions[T],
) -> OAuthCallbackServer[T]:
    provider_name = options.provider_name
    signal = options.signal
    if signal is not None and signal.aborted:
        raise RuntimeError("Login cancelled")

    loop = asyncio.get_running_loop()
    result: asyncio.Future[T | None] = loop.create_future()
    # A cancelled or closed wait may never be observed.
    result.add_done_callback(lambda future: future.cancelled() or future.exception())

    state: dict[str, Any] = {"claimed": False, "settled": False, "timer": None}

    def finish_value(value: T | None) -> None:
        if state["settled"]:
            return
        state["settled"] = True
        _cancel_timer(state)
        if signal is not None:
            signal.remove_event_listener("abort", on_abort)
        if not result.done():
            result.set_result(value)

    def finish_error(error: BaseException) -> None:
        if state["settled"]:
            return
        state["settled"] = True
        _cancel_timer(state)
        if signal is not None:
            signal.remove_event_listener("abort", on_abort)
        if not result.done():
            result.set_exception(error)

    def on_abort() -> None:
        finish_error(RuntimeError("Login cancelled"))

    async def send_page(writer: asyncio.StreamWriter, status: int, html: str) -> None:
        body = html.encode("utf-8")
        head = (
            f"HTTP/1.1 {status} {_STATUS_TEXT.get(status, 'OK')}\r\n"
            "content-type: text/html; charset=utf-8\r\n"
            "cache-control: no-store\r\n"
            f"content-length: {len(body)}\r\n"
            "connection: close\r\n\r\n"
        )
        writer.write(head.encode("ascii") + body)
        with suppress(ConnectionError, asyncio.CancelledError):
            await writer.drain()

    async def handle(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            request_line = await reader.readline()
            while True:
                header = await reader.readline()
                if header in (b"\r\n", b"\n", b""):
                    break
            parts = request_line.decode("latin-1").split()
            if len(parts) < 2:
                await send_page(
                    writer, 404, oauth_error_html("Callback route not found.")
                )
                return
            method, target = parts[0], parts[1]
            url = urlsplit(target)
            if method != "GET" or url.path != options.path:
                await send_page(
                    writer, 404, oauth_error_html("Callback route not found.")
                )
                return
            query = {
                key: values[0]
                for key, values in parse_qs(url.query, keep_blank_values=True).items()
            }
            if options.state is not None and query.get("state") != options.state:
                await send_page(writer, 400, oauth_error_html("State mismatch."))
                return
            if state["claimed"] or state["settled"]:
                await send_page(
                    writer,
                    409,
                    oauth_error_html("This sign-in has already been handled."),
                )
                return
            error = query.get("error")
            if error:
                description = query.get("error_description") or error
                await send_page(
                    writer,
                    400,
                    oauth_error_html(
                        f"{provider_name} authorization failed.", description
                    ),
                )
                finish_error(
                    RuntimeError(f"{provider_name} authorization failed: {description}")
                )
                return
            code = query.get("code")
            if not code:
                await send_page(
                    writer, 400, oauth_error_html("Missing authorization code.")
                )
                return
            state["claimed"] = True
            try:
                value = await options.complete(code)
            except Exception as failure:  # noqa: BLE001 - surfaced on the page and to the waiter
                await send_page(
                    writer,
                    502,
                    oauth_error_html(f"{provider_name} sign-in failed.", str(failure)),
                )
                finish_error(failure)
            else:
                await send_page(
                    writer,
                    200,
                    oauth_success_html(
                        f"Signed in to {provider_name}. You may now close this page."
                    ),
                )
                finish_value(value)
        finally:
            writer.close()
            with suppress(ConnectionError, asyncio.CancelledError):
                await writer.wait_closed()

    server = await asyncio.start_server(handle, host=options.host, port=options.port)
    sockets: list[Any] = list(server.sockets or [])
    if not sockets:
        server.close()
        raise RuntimeError("OAuth callback server did not bind to TCP")
    bound_port = sockets[0].getsockname()[1]

    if signal is not None:
        signal.add_event_listener("abort", on_abort, once=True)
    if options.timeout_ms is not None:
        state["timer"] = loop.call_later(
            options.timeout_ms / 1000,
            lambda: finish_error(RuntimeError(f"{provider_name} sign-in timed out")),
        )

    redirect_host = options.redirect_host or options.host
    host_part = f"[{redirect_host}]" if ":" in redirect_host else redirect_host

    def cancel() -> None:
        if not state["claimed"]:
            finish_value(None)

    def close() -> None:
        finish_error(RuntimeError("OAuth callback server closed"))
        server.close()

    return OAuthCallbackServer(
        redirect_uri=f"http://{host_part}:{bound_port}{options.path}",
        wait=lambda: _awaited(result),
        cancel=cancel,
        close=close,
    )


async def _awaited[T](future: asyncio.Future[T | None]) -> T | None:
    return await future


def _cancel_timer(state: dict[str, Any]) -> None:
    timer = state.get("timer")
    if timer is not None:
        timer.cancel()
        state["timer"] = None


_STATUS_TEXT: dict[int, str] = {
    200: "OK",
    400: "Bad Request",
    404: "Not Found",
    409: "Conflict",
    502: "Bad Gateway",
}


async def wait_for_callback_or_manual_input[T](
    interaction: ProviderAuthInteraction,
    callback: OAuthCallbackServer[T] | None,
    prompt: dict[str, str],
) -> dict[str, Any]:
    """Wait for the browser callback, or for a pasted code or redirect URL.

    Without a callback server only the manual prompt is used.
    """
    manual_abort = AbortController()
    manual_error: BaseException | None = None

    async def manual() -> str | None:
        nonlocal manual_error
        manual_prompt: AuthManualCodePrompt = {
            "type": "manual_code",
            "message": prompt["message"],
            "placeholder": prompt["placeholder"],
            "signal": manual_abort.signal,
        }
        try:
            value = await interaction.prompt(manual_prompt)
        except BaseException as error:  # noqa: BLE001 - re-raised by the caller
            manual_error = error
            if callback is not None:
                callback.cancel()
            return None
        if callback is not None:
            callback.cancel()
        return value

    manual_task = asyncio.ensure_future(manual())
    try:
        value = await callback.wait() if callback is not None else None
        if manual_error is not None:
            raise manual_error
        if value is not None:
            return {"type": "callback", "value": value}
        input_value = await manual_task
        if manual_error is not None:
            raise manual_error
        return {"type": "manual", "input": input_value or ""}
    finally:
        manual_abort.abort()
        if not manual_task.done():
            manual_task.cancel()
            # 提示已中止，其结果不再重要。
            with suppress(BaseException):
                await manual_task
        else:
            manual_task.exception() if not manual_task.cancelled() else None


__all__ = [
    "OAuthCallbackServer",
    "OAuthCallbackServerOptions",
    "start_o_auth_callback_server",
    "wait_for_callback_or_manual_input",
]

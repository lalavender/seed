"""provider 适配器的 SSE 流式传输（Python 专用）。
Python 移植把所有流式请求集中到 :func:`streamSse`，在 ``httpx`` 上实现 WHATWG event-stream 解析规则：

* ``data:`` 行累积并用 ``"\\n"`` 连接；事件在空行（或流结束）且已收集到数据时分发；
* 解析 ``event:``、``id:`` 和 ``retry:`` 字段；
* 忽略注释行（``: keep-alive``）；
* 冒号后的单个前导空格会被去掉；
* 中止 signal 会关闭连接并抛出 :class:`AbortError`。
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

import httpx

from ...utils.abort_signal import AbortError, AbortSignal
from ...utils.provider_retry import ProviderRetryOptions, retry_provider_request

_DEFAULT_TIMEOUT_MS = 10 * 60 * 1000


@dataclass
class SseEvent:
    """一个已分发的 server-sent 事件。"""

    data: str
    event: str | None = None
    id: str | None = None
    retry: int | None = None


class HttpStatusError(Exception):
    """非 2xx 响应；携带状态码、请求头和响应体文本。"""

    def __init__(
        self,
        status: int,
        body: str,
        headers: dict[str, str] | None = None,
        url: str | None = None,
        status_text: str = "",
    ) -> None:
        self.status = status
        self.body = body
        self.headers = headers or {}
        self.url = url
        self.status_text = status_text
        super().__init__(
            f"HTTP {status}{f' {status_text}' if status_text else ''}"
            + (f" for {url}" if url else "")
            + (f": {body[:500]}" if body else "")
        )


def _parse_line(line: str, state: dict[str, Any]) -> SseEvent | None:
    """消费一行；当该行完成一个事件时返回事件。"""
    if line == "":
        if not state["data"]:
            state["event"] = None
            return None
        event = SseEvent(
            data="\n".join(state["data"]),
            event=state["event"],
            id=state["id"],
            retry=state["retry"],
        )
        state["data"] = []
        state["event"] = None
        return event

    if line.startswith(":"):
        return None  # 注释 / keep-alive

    field, sep, value = line.partition(":")
    if sep and value.startswith(" "):
        value = value[1:]

    if field == "data":
        state["data"].append(value)
    elif field == "event":
        state["event"] = value
    elif field == "id" and "\x00" not in value:
        state["id"] = value
    elif field == "retry" and value.isdigit():
        state["retry"] = int(value)
    return None


async def stream_sse(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    content: bytes | None = None,
    signal: AbortSignal | None = None,
    timeout_ms: float = _DEFAULT_TIMEOUT_MS,
    transport: httpx.AsyncBaseTransport | None = None,
    on_open: Callable[[int, dict[str, str]], None] | None = None,
) -> AsyncIterator[SseEvent]:
    """发送 POST（或 GET）请求，并在事件到达时产出解析后的 SSE 事件。

    ``onOpen`` 在请求成功后、消费响应体之前收到响应状态和请求头。
    """
    if signal is not None:
        signal.throw_if_aborted()
    state: dict[str, Any] = {"data": [], "event": None, "id": None, "retry": None}

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout_ms / 1000),
        transport=transport,
    ) as client:
        request = client.build_request(
            method,
            url,
            headers=headers,
            json=json_body if json_body is not None else None,
            content=content,
        )
        try:
            response = await client.send(request, stream=True)
        except httpx.HTTPError:
            if signal is not None and signal.aborted:
                raise AbortError() from None
            raise

        closed = {"value": False}

        async def close_on_abort() -> None:
            # 解除流上挂起的读取。
            closed["value"] = True
            await response.aclose()

        def on_abort() -> None:
            asyncio.ensure_future(close_on_abort())

        if signal is not None:
            signal.add_event_listener("abort", on_abort, once=True)
        try:
            if not response.is_success:
                body = (await response.aread()).decode("utf-8", "replace")
                raise HttpStatusError(
                    response.status_code,
                    body,
                    {key.lower(): value for key, value in response.headers.items()},
                    url,
                    response.reason_phrase,
                )

            if on_open is not None:
                on_open(
                    response.status_code,
                    {key.lower(): value for key, value in response.headers.items()},
                )

            async for line in response.aiter_lines():
                event = _parse_line(line, state)
                if event is not None:
                    yield event
            tail = _parse_line("", state)
            if tail is not None:
                yield tail
        except httpx.HTTPError, httpx.StreamClosed, RuntimeError:
            if (signal is not None and signal.aborted) or closed["value"]:
                raise AbortError() from None
            raise
        finally:
            if signal is not None:
                signal.remove_event_listener("abort", on_abort)
            await response.aclose()


__all__ = [
    "ByteOpen",
    "HttpStatusError",
    "LineOpen",
    "SseEvent",
    "SseOpen",
    "open_byte_stream",
    "open_line_stream",
    "open_sse_stream",
    "stream_bytes",
    "stream_lines",
    "stream_sse",
]


class SseOpen:
    """在 ``retryProviderRequest`` 下打开的流式响应。"""

    def __init__(
        self, generator: AsyncIterator[SseEvent], first: SseEvent | None
    ) -> None:
        self.generator = generator
        self.first = first

    async def __aiter__(self) -> AsyncIterator[SseEvent]:
        if self.first is not None:
            yield self.first
        async for event in self.generator:
            yield event


async def open_sse_stream(
    url: str,
    *,
    headers: dict[str, str],
    json_body: Any,
    signal: AbortSignal | None = None,
    timeout_ms: float | None = None,
    on_response: Callable[[int, dict[str, str]], None] | None = None,
    retry_options: ProviderRetryOptions | None = None,
) -> SseOpen:
    """打开 SSE 流，像 provider SDK 一样重试请求。

    第一个事件会被立即读取，使请求/状态失败发生在重试循环内部，而不是第一次迭代时。
    """

    async def open() -> SseOpen:
        generator = stream_sse(
            "POST",
            url,
            headers=headers,
            json_body=json_body,
            signal=signal,
            timeout_ms=float(timeout_ms or _DEFAULT_TIMEOUT_MS),
            on_open=on_response,
        )
        try:
            first = await generator.__anext__()
        except StopAsyncIteration:
            first = None
        return SseOpen(generator, first)

    return await retry_provider_request(open, retry_options)


class LineOpen:
    """原始行在 ``retryProviderRequest`` 下打开的流式响应。"""

    def __init__(self, generator: AsyncIterator[str], first: str | None) -> None:
        self.generator = generator
        self.first = first

    async def __aiter__(self) -> AsyncIterator[str]:
        if self.first is not None:
            yield self.first
        async for line in self.generator:
            yield line


async def stream_lines(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    signal: AbortSignal | None = None,
    timeout_ms: float = _DEFAULT_TIMEOUT_MS,
    transport: httpx.AsyncBaseTransport | None = None,
    on_open: Callable[[int, dict[str, str]], None] | None = None,
) -> AsyncIterator[str]:
    """发送 POST（或 GET）请求，并产出响应体的原始行。

    与 :func:`streamSse` 不同，分帧留给调用方：空行、事件名、注释和 CRLF/LF 处理都保留。
    """
    if signal is not None:
        signal.throw_if_aborted()

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout_ms / 1000),
        transport=transport,
    ) as client:
        request = client.build_request(
            method,
            url,
            headers=headers,
            json=json_body if json_body is not None else None,
        )
        try:
            response = await client.send(request, stream=True)
        except httpx.HTTPError:
            if signal is not None and signal.aborted:
                raise AbortError() from None
            raise

        closed = {"value": False}

        async def close_on_abort() -> None:
            closed["value"] = True
            await response.aclose()

        def on_abort() -> None:
            asyncio.ensure_future(close_on_abort())

        if signal is not None:
            signal.add_event_listener("abort", on_abort, once=True)
        try:
            if not response.is_success:
                body = (await response.aread()).decode("utf-8", "replace")
                raise HttpStatusError(
                    response.status_code,
                    body,
                    {key.lower(): value for key, value in response.headers.items()},
                    url,
                    response.reason_phrase,
                )

            if on_open is not None:
                on_open(
                    response.status_code,
                    {key.lower(): value for key, value in response.headers.items()},
                )

            async for line in response.aiter_lines():
                yield line
        except httpx.HTTPError, httpx.StreamClosed, RuntimeError:
            if (signal is not None and signal.aborted) or closed["value"]:
                raise AbortError() from None
            raise
        finally:
            if signal is not None:
                signal.remove_event_listener("abort", on_abort)
            await response.aclose()


async def open_line_stream(
    url: str,
    *,
    headers: dict[str, str],
    json_body: Any,
    signal: AbortSignal | None = None,
    timeout_ms: float | None = None,
    on_response: Callable[[int, dict[str, str]], None] | None = None,
    retry_options: ProviderRetryOptions | None = None,
) -> LineOpen:
    """打开行流，像 provider SDK 一样重试请求。"""

    async def open() -> LineOpen:
        generator = stream_lines(
            "POST",
            url,
            headers=headers,
            json_body=json_body,
            signal=signal,
            timeout_ms=float(timeout_ms or _DEFAULT_TIMEOUT_MS),
            on_open=on_response,
        )
        try:
            first = await generator.__anext__()
        except StopAsyncIteration:
            first = None
        return LineOpen(generator, first)

    return await retry_provider_request(open, retry_options)


class ByteOpen:
    """原始响应体字节在 ``retryProviderRequest`` 下打开的流式响应。"""

    def __init__(self, generator: AsyncIterator[bytes], first: bytes | None) -> None:
        self.generator = generator
        self.first = first

    async def __aiter__(self) -> AsyncIterator[bytes]:
        if self.first is not None:
            yield self.first
        async for chunk in self.generator:
            yield chunk


async def stream_bytes(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    content: bytes | None = None,
    signal: AbortSignal | None = None,
    timeout_ms: float = _DEFAULT_TIMEOUT_MS,
    transport: httpx.AsyncBaseTransport | None = None,
    on_open: Callable[[int, dict[str, str]], None] | None = None,
) -> AsyncIterator[bytes]:
    """发送 POST（或 GET）请求，并产出响应体的原始字节块。

    分帧（例如 AWS event-stream 格式）留给调用方。
    """
    if signal is not None:
        signal.throw_if_aborted()

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout_ms / 1000),
        transport=transport,
    ) as client:
        request = client.build_request(
            method,
            url,
            headers=headers,
            json=json_body if json_body is not None else None,
            content=content,
        )
        try:
            response = await client.send(request, stream=True)
        except httpx.HTTPError:
            if signal is not None and signal.aborted:
                raise AbortError() from None
            raise

        closed = {"value": False}

        async def close_on_abort() -> None:
            closed["value"] = True
            await response.aclose()

        def on_abort() -> None:
            asyncio.ensure_future(close_on_abort())

        if signal is not None:
            signal.add_event_listener("abort", on_abort, once=True)
        try:
            if not response.is_success:
                body = (await response.aread()).decode("utf-8", "replace")
                raise HttpStatusError(
                    response.status_code,
                    body,
                    {key.lower(): value for key, value in response.headers.items()},
                    url,
                    response.reason_phrase,
                )

            if on_open is not None:
                on_open(
                    response.status_code,
                    {key.lower(): value for key, value in response.headers.items()},
                )

            async for chunk in response.aiter_bytes():
                yield chunk
        except httpx.HTTPError, httpx.StreamClosed, RuntimeError:
            if (signal is not None and signal.aborted) or closed["value"]:
                raise AbortError() from None
            raise
        finally:
            if signal is not None:
                signal.remove_event_listener("abort", on_abort)
            await response.aclose()


async def open_byte_stream(
    url: str,
    *,
    headers: dict[str, str],
    json_body: Any = None,
    content: bytes | None = None,
    signal: AbortSignal | None = None,
    timeout_ms: float | None = None,
    on_response: Callable[[int, dict[str, str]], None] | None = None,
    retry_options: ProviderRetryOptions | None = None,
) -> ByteOpen:
    """打开原始字节流，像 provider SDK 一样重试请求。"""

    async def open() -> ByteOpen:
        generator = stream_bytes(
            "POST",
            url,
            headers=headers,
            json_body=json_body,
            content=content,
            signal=signal,
            timeout_ms=float(timeout_ms or _DEFAULT_TIMEOUT_MS),
            on_open=on_response,
        )
        try:
            first = await generator.__anext__()
        except StopAsyncIteration:
            first = None
        return ByteOpen(generator, first)

    return await retry_provider_request(open, retry_options)

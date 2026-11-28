"""SSE streaming transport for the provider adapters (Python-specific).

Upstream adapters use provider SDKs or ``fetch`` with their own SSE parsers.
The Python port funnels every streaming request through :func:`streamSse`, which
implements the WHATWG event-stream parsing rules over ``httpx``:

* ``data:`` lines accumulate and join with ``"\\n"``; the event dispatches on a
  blank line (or at end of stream) and only when data was collected;
* ``event:``, ``id:``, and ``retry:`` fields are parsed;
* comment lines (``: keep-alive``) are ignored;
* a single leading space after the colon is stripped;
* aborting the signal closes the connection and raises :class:`AbortError`.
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
    """One dispatched server-sent event."""

    data: str
    event: str | None = None
    id: str | None = None
    retry: int | None = None


class HttpStatusError(Exception):
    """A non-2xx response; carries the status, headers, and body text."""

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
    """Consume one line; return an event when the line completes one."""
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
        return None  # comment / keep-alive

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
    """POST (or GET) a request and yield parsed SSE events as they arrive.

    ``onOpen`` receives the response status and headers once the request
    succeeded, before the body is consumed.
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
            # Unblocks a pending read on the stream.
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
    """A streamed response opened under ``retryProviderRequest``."""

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
    """Open an SSE stream, retrying the request the way provider SDKs do.

    The first event is read eagerly so request/status failures happen inside the
    retry loop instead of on the first iteration.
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
    """A streamed response whose raw lines are opened under ``retryProviderRequest``."""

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
    """POST (or GET) a request and yield the response body's raw lines.

    Unlike :func:`streamSse`, framing is left to the caller: blank lines, event
    names, comments, and CRLF/LF handling are all preserved.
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
    """Open a line stream, retrying the request the way provider SDKs do."""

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
    """A streamed response whose raw body bytes are opened under ``retryProviderRequest``."""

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
    """POST (or GET) a request and yield the response body's raw byte chunks.

    Framing (e.g. the AWS event-stream format) is left to the caller.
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
    """Open a raw byte stream, retrying the request the way provider SDKs do."""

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

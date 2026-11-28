"""HTTP 请求辅助函数。"""

from dataclasses import dataclass
from typing import Any

import httpx

from .abort import race_with_abort_signal
from .abort_signal import AbortSignal


@dataclass
class HttpResponse:
    status: int
    body: Any
    text: str
    # False when the body was not valid JSON.
    json_valid: bool
    status_text: str = ""
    headers: dict[str, str] | None = None

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def error_field(self, name: str) -> Any:
        return self.body.get(name) if isinstance(self.body, dict) else None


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
    """Send one HTTP request and return status, parsed JSON (if any), and raw text."""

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

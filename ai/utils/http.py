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
    """发送一次 HTTP 请求，返回状态、解析后的 JSON（如有）和原始文本。"""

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

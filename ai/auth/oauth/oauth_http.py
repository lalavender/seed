"""OAuth 流程的 HTTP helper。

实现位于 ``ai/utils/http.py``；此模块重新导出它，并保留模块级 transport 钩子，便于测试注入。
"""

from typing import Any

import httpx

from ...utils.abort_signal import AbortSignal
from ...utils.http import HttpResponse
from ...utils.http import request as _request

# 测试可注入 transport（例如 ``httpx.MockTransport``）。
_transport: httpx.AsyncBaseTransport | None = None


async def request(
    method: str,
    url: str,
    *,
    json_body: Any = None,
    form: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    signal: AbortSignal | None = None,
    timeout_ms: float = 30_000,
) -> HttpResponse:
    """通过模块 transport 发送一次 HTTP 请求。"""
    return await _request(
        method,
        url,
        json_body=json_body,
        form=form,
        headers=headers,
        signal=signal,
        timeout_ms=timeout_ms,
        transport=_transport,
    )

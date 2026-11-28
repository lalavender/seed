"""HTTP helper for the OAuth flows.

The implementation lives in ``ai/utils/http.py``; this module re-exports it and
keeps a module-level transport hook so tests can inject one.
"""

from typing import Any

import httpx

from ...utils.abort_signal import AbortSignal
from ...utils.http import HttpResponse
from ...utils.http import request as _request

# Tests inject a transport (e.g. ``httpx.MockTransport``).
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
    """Send one HTTP request through the module transport."""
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

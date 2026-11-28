"""可信 URL 校验辅助函数。"""

from typing import Any
from urllib.parse import urlsplit, urlunsplit

_ALLOWED_SCHEMES = ("https", "http")


def trusted_http_url(value: Any) -> str | None:
    """The ``http:``/``https:`` URL ``value`` names, or None.

    Login flows open server-supplied URLs with the platform URL handler, which
    would also launch a ``file:`` URL or a custom protocol handler. Only URLs with
    a scheme, a host, and no embedded credentials are trusted.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return None
    if (
        parts.scheme.lower() not in _ALLOWED_SCHEMES
        or not parts.netloc
        or not parts.hostname
    ):
        return None
    if parts.username or parts.password:
        return None
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc, parts.path, parts.query, parts.fragment)
    )

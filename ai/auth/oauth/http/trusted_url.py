"""可信 URL 校验辅助函数。"""

from typing import Any
from urllib.parse import urlsplit, urlunsplit

_ALLOWED_SCHEMES = ("https", "http")


def trusted_http_url(value: Any) -> str | None:
    """``value`` 指向的 ``http:``/``https:`` URL，否则为 None。

    登录流程会用平台 URL 处理器打开服务端提供的 URL，这也会启动 ``file:`` URL 或自定义协议处理器。只信任带 scheme、带 host 且不含内嵌凭据的 URL。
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

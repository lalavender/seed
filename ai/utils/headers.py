"""请求头辅助函数。"""

from collections.abc import Iterable, Mapping
from typing import Any, cast


def headers_to_record(headers: Iterable[tuple[str, str]] | Any) -> dict[str, str]:
    """把 ``Headers`` 风格对象（``.items()``）转换为普通 record。"""
    entries = headers.items() if isinstance(headers, Mapping) else headers
    return dict(cast("Iterable[tuple[str, str]]", entries))


def provider_headers_to_record(
    *header_sources: Mapping[str, str | None] | None,
) -> dict[str, str] | None:
    """大小写不敏感地合并 provider 请求头来源；``None`` 移除名称。"""
    merged: dict[str, tuple[str, str]] = {}
    for source in header_sources:
        for name, value in (source or {}).items():
            normalized_name = name.lower()
            merged.pop(normalized_name, None)
            if value is not None:
                merged[normalized_name] = (name, value)
    if not merged:
        return None
    return dict(merged.values())


def lookup_header(headers: Mapping[str, str] | None, name: str) -> str | None:
    """大小写不敏感的请求头读取，与 ``Headers.get()`` 一致。"""
    if headers is None:
        return None
    lowered = name.lower()
    for key, value in headers.items():
        if key.lower() == lowered:
            return value
    return None

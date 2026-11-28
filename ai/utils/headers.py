"""请求头辅助函数。"""

from collections.abc import Iterable, Mapping
from typing import Any, cast


def headers_to_record(headers: Iterable[tuple[str, str]] | Any) -> dict[str, str]:
    """Convert a ``Headers``-like object (``.items()``) to a plain record."""
    entries = headers.items() if isinstance(headers, Mapping) else headers
    return dict(cast("Iterable[tuple[str, str]]", entries))


def provider_headers_to_record(
    *header_sources: Mapping[str, str | None] | None,
) -> dict[str, str] | None:
    """Merge provider header sources case-insensitively; ``None`` removes a name."""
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
    """Case-insensitive header read, as ``Headers.get()`` does."""
    if headers is None:
        return None
    lowered = name.lower()
    for key, value in headers.items():
        if key.lower() == lowered:
            return value
    return None

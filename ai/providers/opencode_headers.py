"""OpenCode 请求头辅助函数。"""

from typing import Any, cast

from ..types import ProviderHeaders, ProviderStreams, StreamOptions

OPENCODE_SESSION_HEADER = "x-opencode-session"


def _has_header(headers: ProviderHeaders | None, name: str) -> bool:
    expected = name.lower()
    return any(key.lower() == expected for key in (headers or {}))


def _with_session_header(options: StreamOptions | None) -> StreamOptions | None:
    session_id_value = options.get("sessionId") if options is not None else None
    if options is None or not session_id_value:
        return options
    if _has_header(options.get("headers"), OPENCODE_SESSION_HEADER):
        return options
    return {
        **options,
        "headers": {
            **(options.get("headers") or {}),
            OPENCODE_SESSION_HEADER: session_id_value,
        },
    }


class _OpenCodeStreams:
    def __init__(self, streams: ProviderStreams) -> None:
        self._streams = streams

    def stream(self, model: Any, context: Any, options: Any = None) -> Any:
        return self._streams.stream(model, context, _with_session_header(options))

    def stream_simple(self, model: Any, context: Any, options: Any = None) -> Any:
        return self._streams.stream_simple(
            model, context, cast("Any", _with_session_header(options))
        )


def with_open_code_session_header(streams: ProviderStreams) -> ProviderStreams:
    """Adds OpenCode's required per-conversation routing header before API dispatch."""
    return _OpenCodeStreams(streams)

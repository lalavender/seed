"""assistant 流生命周期回调的统一实现。"""

from collections.abc import Callable, Mapping, MutableMapping
from typing import Any, cast

from ..types import AssistantMessage, Model
from ..utils.http import format_provider_error, normalize_provider_error
from ..utils.streaming import AssistantMessageEventStream


def make_on_response(
    model: Model[Any], options: Mapping[str, Any] | None
) -> Callable[[int, dict[str, str]], None] | None:
    """把 provider 的 ``onResponse`` 选项适配为 transport 回调。"""
    callback = options.get("onResponse") if options is not None else None
    if callback is None:
        return None

    def opened(status: int, headers: dict[str, str]) -> None:
        callback({"status": status, "headers": headers}, model)

    return opened


def emit_stream_error(
    event_stream: AssistantMessageEventStream,
    output: MutableMapping[str, Any],
    options: Mapping[str, Any] | None,
    error: BaseException,
    formatter: Callable[[BaseException], str] = lambda error: format_provider_error(
        normalize_provider_error(error)
    ),
) -> None:
    """把异常编码为 ``error`` 事件并结束流。"""
    signal = options.get("signal") if options is not None else None
    output["stopReason"] = (
        "aborted" if signal is not None and signal.aborted else "error"
    )
    output["errorMessage"] = formatter(error)
    event_stream.push(
        {
            "type": "error",
            "reason": "aborted" if output["stopReason"] == "aborted" else "error",
            "error": cast("AssistantMessage", output),
        }
    )
    event_stream.end()

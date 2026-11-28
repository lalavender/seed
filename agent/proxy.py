"""通过 proxy server 流式接收 assistant 事件。"""

import asyncio
import json
import urllib.error
import urllib.request
from contextlib import suppress
from typing import Any, Literal, NotRequired, TypedDict

from ai.types import Api, Context, Model, ProviderId, StopReason, Usage, empty_usage
from ai.utils.event_stream import EventStream
from ai.utils.json_parse import parse_streaming_json

from .utils import now_ms, safe_json_stringify, spawn


class ProxyPartialMessage(TypedDict):
    """正在由 proxy 事件组装的助手消息。

    ``content`` 保持为 ``list[Any]``：先用 ``None`` 占位符追加槽位，这样后续事件
    就能在这些块还不存在时按 ``contentIndex`` 访问它们。
    """

    role: Literal["assistant"]
    content: list[Any]
    api: Api
    provider: ProviderId
    model: str
    usage: Usage
    stopReason: StopReason
    timestamp: int
    errorMessage: NotRequired[str]


ProxyAssistantMessageEvent = dict[str, Any]

_PROXY_OPTION_KEYS = (
    "temperature",
    "maxTokens",
    "reasoning",
    "cacheRetention",
    "sessionId",
    "headers",
    "metadata",
    "transport",
    "thinkingBudgets",
    "maxRetryDelayMs",
)


class ProxyMessageEventStream(EventStream):
    """以 done/error 事件结束的 proxy 事件流。"""

    def __init__(self) -> None:
        """配置 proxy 流的终止事件与结果提取。"""
        super().__init__(
            lambda event: event["type"] == "done" or event["type"] == "error",
            _extract_final_message,
        )


def _extract_final_message(event: dict[str, Any]) -> dict[str, Any]:
    if event["type"] == "done":
        return event["message"]
    if event["type"] == "error":
        return event["error"]
    raise ValueError("Unexpected event type")


class ProxyStreamOptions(dict[str, Any]):
    """``ProxyStreamOptions``：stream options 加上 ``authToken`` 和 ``proxyUrl``。"""


def build_proxy_request_options(options: dict[str, Any]) -> dict[str, Any]:
    """筛出允许发给 proxy server 的 stream 选项。"""
    return {key: options.get(key) for key in _PROXY_OPTION_KEYS}


def stream_proxy(
    model: Model, context: Context, options: ProxyStreamOptions
) -> ProxyMessageEventStream:
    """通过 proxy server 流式传输，而不是直接调用 LLM provider。

    服务端会从 delta 事件中去掉 ``partial`` 字段以节省带宽；
    partial 消息由客户端在本地重建。

    创建需要走 proxy 的 Agent 时，把它作为 ``streamFn`` 选项使用。
    """
    stream = ProxyMessageEventStream()

    async def _run() -> None:
        # 初始化 partial 消息，后续会从事件中逐步构建
        partial: ProxyPartialMessage = {
            "role": "assistant",
            "stopReason": "stop",
            "content": [],
            "api": model["api"],
            "provider": model["provider"],
            "model": model["id"],
            "usage": empty_usage(),
            "timestamp": now_ms(),
        }

        reader_state: dict[str, Any] = {"response": None}
        signal = options.get("signal")

        def abort_handler() -> None:
            response = reader_state["response"]
            if response is not None:
                with suppress(Exception):  # 中止时关闭失败可忽略
                    response.close()

        if signal is not None:
            signal.add_event_listener("abort", abort_handler)

        try:
            url = f"{options['proxyUrl']}/api/stream"
            body = safe_json_stringify(
                {
                    "model": model,
                    "context": context,
                    "options": build_proxy_request_options(options),
                }
            ).encode("utf-8")
            request = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Authorization": f"Bearer {options['authToken']}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )

            def _open() -> Any:
                return urllib.request.urlopen(request)

            try:
                response = await asyncio.get_running_loop().run_in_executor(None, _open)
            except urllib.error.HTTPError as http_error:
                error_message = f"Proxy error: {http_error.code} {http_error.reason}"
                try:
                    error_data = json.loads(http_error.read().decode("utf-8"))
                    if isinstance(error_data, dict) and error_data.get("error"):
                        error_message = f"Proxy error: {error_data['error']}"
                except Exception:  # noqa: BLE001, S110 - 无法解析错误响应时保留默认消息
                    # 无法解析错误响应
                    pass
                raise RuntimeError(error_message) from http_error

            reader_state["response"] = response
            buffer = ""

            while True:
                chunk = await asyncio.get_running_loop().run_in_executor(
                    None, response.read, 4096
                )
                if not chunk:
                    break

                if signal is not None and signal.aborted:
                    raise RuntimeError("Request aborted by user")

                buffer += chunk.decode("utf-8", errors="replace")
                lines = buffer.split("\n")
                buffer = lines.pop() or ""

                for line in lines:
                    if line.startswith("data: "):
                        data = line[6:].strip()
                        if data:
                            proxy_event = json.loads(data)
                            event = process_proxy_event(proxy_event, partial)
                            if event is not None:
                                stream.push(event)

            if signal is not None and signal.aborted:
                raise RuntimeError("Request aborted by user")

            stream.end()
        except Exception as error:  # noqa: BLE001 - 流内错误编码为 error 事件
            error_message = str(error)
            aborted = bool(signal is not None and signal.aborted)
            reason: StopReason = "aborted" if aborted else "error"
            partial["stopReason"] = reason
            partial["errorMessage"] = error_message
            stream.push({"type": "error", "reason": reason, "error": partial})
            stream.end()
        finally:
            if signal is not None:
                signal.remove_event_listener("abort", abort_handler)

    spawn(_run())
    return stream


def _set_content(partial: ProxyPartialMessage, index: int, block: Any) -> None:
    content = partial["content"]
    while len(content) <= index:
        content.append(None)
    content[index] = block


def _get_content(partial: ProxyPartialMessage, index: int) -> Any:
    content = partial["content"]
    if 0 <= index < len(content):
        return content[index]
    return None


def process_proxy_event(
    proxy_event: dict[str, Any], partial: ProxyPartialMessage
) -> dict[str, Any] | None:
    """处理一个 proxy 事件并更新 partial 消息。"""
    event_type = proxy_event["type"]

    if event_type == "start":
        return {"type": "start", "partial": partial}

    if event_type == "text_start":
        _set_content(partial, proxy_event["contentIndex"], {"type": "text", "text": ""})
        return {
            "type": "text_start",
            "contentIndex": proxy_event["contentIndex"],
            "partial": partial,
        }

    if event_type == "text_delta":
        content = _get_content(partial, proxy_event["contentIndex"])
        if content is not None and content.get("type") == "text":
            content["text"] += proxy_event["delta"]
            return {
                "type": "text_delta",
                "contentIndex": proxy_event["contentIndex"],
                "delta": proxy_event["delta"],
                "partial": partial,
            }
        raise RuntimeError("Received text_delta for non-text content")

    if event_type == "text_end":
        content = _get_content(partial, proxy_event["contentIndex"])
        if content is not None and content.get("type") == "text":
            content["textSignature"] = proxy_event.get("contentSignature")
            return {
                "type": "text_end",
                "contentIndex": proxy_event["contentIndex"],
                "content": content["text"],
                "partial": partial,
            }
        raise RuntimeError("Received text_end for non-text content")

    if event_type == "thinking_start":
        _set_content(
            partial, proxy_event["contentIndex"], {"type": "thinking", "thinking": ""}
        )
        return {
            "type": "thinking_start",
            "contentIndex": proxy_event["contentIndex"],
            "partial": partial,
        }

    if event_type == "thinking_delta":
        content = _get_content(partial, proxy_event["contentIndex"])
        if content is not None and content.get("type") == "thinking":
            content["thinking"] += proxy_event["delta"]
            return {
                "type": "thinking_delta",
                "contentIndex": proxy_event["contentIndex"],
                "delta": proxy_event["delta"],
                "partial": partial,
            }
        raise RuntimeError("Received thinking_delta for non-thinking content")

    if event_type == "thinking_end":
        content = _get_content(partial, proxy_event["contentIndex"])
        if content is not None and content.get("type") == "thinking":
            content["thinkingSignature"] = proxy_event.get("contentSignature")
            return {
                "type": "thinking_end",
                "contentIndex": proxy_event["contentIndex"],
                "content": content["thinking"],
                "partial": partial,
            }
        raise RuntimeError("Received thinking_end for non-thinking content")

    if event_type == "tool_call_start":
        _set_content(
            partial,
            proxy_event["contentIndex"],
            {
                "type": "tool_call",
                "id": proxy_event["id"],
                "name": proxy_event["toolName"],
                "arguments": {},
                "partialJson": "",
            },
        )
        return {
            "type": "tool_call_start",
            "contentIndex": proxy_event["contentIndex"],
            "partial": partial,
        }

    if event_type == "tool_call_delta":
        content = _get_content(partial, proxy_event["contentIndex"])
        if content is not None and content.get("type") == "tool_call":
            content["partialJson"] = (content.get("partialJson") or "") + proxy_event[
                "delta"
            ]
            content["arguments"] = parse_streaming_json(content["partialJson"]) or {}
            _set_content(
                partial, proxy_event["contentIndex"], dict(content)
            )  # 触发响应式更新
            return {
                "type": "tool_call_delta",
                "contentIndex": proxy_event["contentIndex"],
                "delta": proxy_event["delta"],
                "partial": partial,
            }
        raise RuntimeError("Received tool_call_delta for non-tool_call content")

    if event_type == "tool_call_end":
        content = _get_content(partial, proxy_event["contentIndex"])
        if content is not None and content.get("type") == "tool_call":
            content.pop("partialJson", None)
            return {
                "type": "tool_call_end",
                "contentIndex": proxy_event["contentIndex"],
                "tool_call": content,
                "partial": partial,
            }
        return None

    if event_type == "done":
        partial["stopReason"] = proxy_event["reason"]
        partial["usage"] = proxy_event["usage"]
        return {"type": "done", "reason": proxy_event["reason"], "message": partial}

    if event_type == "error":
        partial["stopReason"] = proxy_event["reason"]
        error_message = proxy_event.get("errorMessage")
        if error_message is not None:
            partial["errorMessage"] = error_message
        partial["usage"] = proxy_event["usage"]
        return {"type": "error", "reason": proxy_event["reason"], "error": partial}

    print(f"Unhandled proxy event type: {proxy_event.get('type')}")
    return None

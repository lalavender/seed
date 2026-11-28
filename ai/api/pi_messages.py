"""Streams the ``pi-messages`` protocol: one POST of ``{model, context, options}`` to
``<baseUrl>/messages``, answered by an SSE stream of serialized assistant-message
events plus a terminal ``done``/``error`` event.
"""

import asyncio
import json
import time
from typing import Any, Literal, TypedDict, cast
from urllib.parse import urlsplit, urlunsplit

from ..providers.model_schema import CacheRetention, ThinkingLevel
from ..types import (
    AssistantMessage,
    AssistantMessageEvent,
    JsonObject,
    Model,
    ProviderEnv,
    SimpleStreamOptions,
    StreamOptions,
    TranscriptContext,
)
from ..utils.diagnostics import (
    append_assistant_message_diagnostic,
    create_assistant_message_diagnostic,
)
from ..utils.event_stream import AssistantMessageEventStream
from ..utils.headers import provider_headers_to_record
from ..utils.json_parse import parse_streaming_json
from ..utils.provider_env import get_provider_env_value
from ..utils.provider_retry import ProviderRetryOptions
from .core.transport import HttpStatusError, open_sse_stream

MAX_DIAGNOSTIC_STRING_CHARS = 8192


class PiMessagesNamedToolChoice(TypedDict):
    type: Literal["function"]
    function: dict[str, str]


type PiMessagesToolChoice = (
    Literal["auto", "none", "required"] | PiMessagesNamedToolChoice
)


class PiMessagesOptions(StreamOptions, total=False):
    reasoning: ThinkingLevel
    toolChoice: PiMessagesToolChoice
    # Ask the backend for debug metadata (e.g. routing response headers).
    debug: bool


class PiMessagesRewriteImpact(TypedDict):
    """Impact summary of a server-side message rewrite (e.g. a gateway policy)."""

    policyId: str
    policyVersion: int
    changed: bool
    tokenCountChange: int
    messageCountChange: int
    systemPromptChanged: bool


class PiMessagesUsage(TypedDict):
    input: int
    output: int
    cacheRead: int
    cacheWrite: int
    totalTokens: int
    cost: Any


#: Serialized assistant-message event sent by a pi-messages backend.
#:
#: The wire payload is JSON discriminated by ``type``: ``start``, ``text_start``,
#: ``text_delta``, ``text_end``, ``thinking_start``, ``thinking_delta``,
#: ``thinking_end``, ``toolcall_start``, ``toolcall_delta``, ``toolcall_end``,
#: ``done``, and ``error``.
#: The port keeps it as a plain object because adapters forward it untouched.
type PiMessagesEvent = dict[str, Any]


class PiMessagesResponseError(Exception):
    def __init__(
        self, message: str, code: str | None, diagnostic_details: JsonObject
    ) -> None:
        super().__init__(message)
        self.code = code
        self.diagnostic_details = diagnostic_details


def parse_pi_messages_error_body(body: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(body)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    error = parsed.get("error")
    if not isinstance(error, dict):
        return None
    return parsed


def truncate_diagnostic_string(value: str) -> str:
    return (
        f"{value[:MAX_DIAGNOSTIC_STRING_CHARS]}…"
        if len(value) > MAX_DIAGNOSTIC_STRING_CHARS
        else value
    )


def format_pi_messages_response_error(
    status: int,
    status_text: str,
    body: str,
    error_body: dict[str, Any] | None,
) -> str:
    error = (error_body or {}).get("error") or {}
    message = error.get("message") if isinstance(error.get("message"), str) else None
    code = error.get("code") if isinstance(error.get("code"), str) else None
    suffix = message if message is not None else body
    code_suffix = f" ({code})" if code else ""
    return f"{status} {status_text}: {suffix}{code_suffix}"


def create_pi_messages_response_error(
    model: Model[Literal["pi-messages"]],
    url: str,
    status: int,
    status_text: str,
    body: str,
) -> PiMessagesResponseError:
    error_body = parse_pi_messages_error_body(body)
    error = (error_body or {}).get("error") or {}
    code = error.get("code") if isinstance(error.get("code"), str) else None
    details: dict[str, Any] = {
        "version": 1,
        "provider": model["provider"],
        "model": model["id"],
        "url": url,
        "status": status,
        "statusText": status_text,
    }
    if error_body is not None:
        details["error"] = error
    else:
        details["body"] = truncate_diagnostic_string(body)
    details["timestampMs"] = int(time.time() * 1000)
    return PiMessagesResponseError(
        format_pi_messages_response_error(status, status_text, body, error_body),
        code,
        cast("JsonObject", details),
    )


def create_empty_usage() -> dict[str, Any]:
    return {
        "input": 0,
        "output": 0,
        "cacheRead": 0,
        "cacheWrite": 0,
        "totalTokens": 0,
        "cost": {
            "input": 0,
            "output": 0,
            "cacheRead": 0,
            "cacheWrite": 0,
            "total": 0,
        },
    }


def append_rewrite_diagnostic(message: Any, rewrite: dict[str, Any] | None) -> None:
    if not rewrite:
        return
    append_assistant_message_diagnostic(
        message,
        {
            "type": "pi_messages_rewrite",
            "timestamp": int(time.time() * 1000),
            "details": dict(rewrite),
        },
    )


def _set_content_block(content: list[Any], index: int, block: dict[str, Any]) -> None:
    while len(content) <= index:
        content.append(None)
    content[index] = block


def create_event_converter(
    model: Model[Literal["pi-messages"]],
) -> Any:
    partial: dict[str, Any] = {
        "role": "assistant",
        "content": [],
        "api": model["api"],
        "provider": model["provider"],
        "model": model["id"],
        "usage": create_empty_usage(),
        "stopReason": "pending",
        "timestamp": int(time.time() * 1000),
    }
    tool_json: dict[int, str] = {}

    def convert(event: dict[str, Any]) -> dict[str, Any]:
        event_type = event.get("type")
        content: list[Any] = partial["content"]

        def block_at(index: int) -> dict[str, Any] | None:
            return content[index] if 0 <= index < len(content) else None

        if event_type == "done":
            partial["stopReason"] = event.get("reason")
            partial["usage"] = event.get("usage")
            if (response_id_value := event.get("responseId")) is not None:
                partial["responseId"] = response_id_value
            if (
                provider_thinking_level_value := event.get("providerThinkingLevel")
            ) is not None:
                partial["providerThinkingLevel"] = provider_thinking_level_value
            append_rewrite_diagnostic(partial, event.get("rewrite"))
            return {
                "type": "done",
                "reason": event.get("reason"),
                "message": partial,
            }
        if event_type == "error":
            partial["stopReason"] = event.get("reason")
            partial["usage"] = event.get("usage")
            if (error_message_value := event.get("errorMessage")) is not None:
                partial["errorMessage"] = error_message_value
            if (response_id_value := event.get("responseId")) is not None:
                partial["responseId"] = response_id_value
            if (
                provider_thinking_level_value := event.get("providerThinkingLevel")
            ) is not None:
                partial["providerThinkingLevel"] = provider_thinking_level_value
            append_rewrite_diagnostic(partial, event.get("rewrite"))
            return {
                "type": "error",
                "reason": event.get("reason"),
                "error": partial,
            }
        if event_type == "start":
            pass
        elif event_type == "text_start":
            _set_content_block(
                content, event["contentIndex"], {"type": "text", "text": ""}
            )
        elif event_type == "text_delta":
            block = block_at(event["contentIndex"])
            if block is not None:
                block["text"] = block.get("text", "") + event["delta"]
        elif event_type == "text_end":
            block = block_at(event["contentIndex"])
            if block is not None:
                block["text"] = event["content"]
                if (
                    content_signature_value := event.get("contentSignature")
                ) is not None:
                    block["textSignature"] = content_signature_value
        elif event_type == "thinking_start":
            _set_content_block(
                content, event["contentIndex"], {"type": "thinking", "thinking": ""}
            )
        elif event_type == "thinking_delta":
            block = block_at(event["contentIndex"])
            if block is not None:
                block["thinking"] = block.get("thinking", "") + event["delta"]
        elif event_type == "thinking_end":
            block = block_at(event["contentIndex"])
            if block is not None:
                block["thinking"] = event["content"]
                if (
                    content_signature_value := event.get("contentSignature")
                ) is not None:
                    block["thinkingSignature"] = content_signature_value
                if (redacted_value := event.get("redacted")) is not None:
                    block["redacted"] = redacted_value
        elif event_type == "toolcall_start":
            _set_content_block(
                content,
                event["contentIndex"],
                {
                    "type": "toolCall",
                    "id": event.get("id"),
                    "name": event.get("toolName"),
                    "arguments": {},
                },
            )
            tool_json[event["contentIndex"]] = ""
        elif event_type == "toolcall_delta":
            index = event["contentIndex"]
            partial_json = tool_json.get(index, "") + event["delta"]
            tool_json[index] = partial_json
            block = block_at(index)
            if block is not None:
                block["arguments"] = parse_streaming_json(partial_json)
        elif event_type == "toolcall_end":
            block = block_at(event["contentIndex"])
            if block is not None:
                block.update(event.get("toolCall") or {})
            tool_json.pop(event["contentIndex"], None)
            return {
                "type": "toolcall_end",
                "contentIndex": event["contentIndex"],
                "toolCall": block,
                "partial": partial,
            }

        return {**event, "partial": partial}

    return convert


def create_error_event(
    model: Model[Literal["pi-messages"]], error: BaseException, aborted: bool
) -> AssistantMessageEvent:
    reason: Any = "aborted" if aborted else "error"
    assistant_message: AssistantMessage = {
        "role": "assistant",
        "content": [],
        "api": model["api"],
        "provider": model["provider"],
        "model": model["id"],
        "usage": cast("Any", create_empty_usage()),
        "stopReason": reason,
        "errorMessage": str(error) or type(error).__name__,
        "timestamp": int(time.time() * 1000),
    }

    if not aborted and isinstance(error, PiMessagesResponseError):
        append_assistant_message_diagnostic(
            assistant_message,
            create_assistant_message_diagnostic(
                "pi_messages_response_failure", error, error.diagnostic_details
            ),
        )

    return {"type": "error", "reason": reason, "error": assistant_message}


def resolve_cache_retention(
    cache_retention: CacheRetention | None, env: ProviderEnv | None = None
) -> CacheRetention | None:
    if cache_retention:
        return cache_retention
    # Backend defaults apply when unset; only the legacy env opt-in is mapped.
    return (
        "long"
        if get_provider_env_value("SEED_CACHE_RETENTION", env) == "long"
        else None
    )


def _request_url(model: Model[Literal["pi-messages"]], debug: bool) -> str:
    base = model["baseUrl"].rstrip("/")
    parts = urlsplit(f"{base}/messages")
    query = "debug=1" if debug else ""
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def _merge_headers(base: dict[str, str], overrides: Any) -> dict[str, str]:
    merged = dict(base)
    for name, value in (provider_headers_to_record(overrides) or {}).items():
        existing = next((key for key in merged if key.lower() == name.lower()), None)
        if existing is not None:
            del merged[existing]
        merged[name] = value
    return merged


def _build_payload(
    model: Model[Literal["pi-messages"]],
    context: TranscriptContext,
    options: PiMessagesOptions,
) -> dict[str, Any]:
    request_options: dict[str, Any] = {}
    for key in (
        "temperature",
        "maxTokens",
        "reasoning",
        "sessionId",
        "toolChoice",
    ):
        option_value = options.get(key)
        if option_value is not None:
            request_options[key] = option_value
    cache_retention = resolve_cache_retention(
        options.get("cacheRetention"), options.get("env")
    )
    if cache_retention is not None:
        request_options["cacheRetention"] = cache_retention
    return {"model": model["id"], "context": context, "options": request_options}


def stream(
    model: Model[Literal["pi-messages"]],
    context: TranscriptContext,
    options: PiMessagesOptions | None = None,
) -> AssistantMessageEventStream:
    options = options or {}
    event_stream = AssistantMessageEventStream()
    convert_event = create_event_converter(model)

    async def run() -> None:
        try:
            api_key = options.get("apiKey")
            if not api_key:
                raise RuntimeError(
                    f'No API key provided for provider "{model["provider"]}"'
                )

            url = _request_url(model, bool(options.get("debug")))

            payload: Any = _build_payload(model, context, options)
            on_payload = options.get("onPayload")
            if on_payload is not None:
                next_payload = await _maybe_await(
                    on_payload(payload, cast("Model[Any]", model))
                )
                if next_payload is not None:
                    payload = next_payload

            headers = _merge_headers(
                {
                    "authorization": f"Bearer {api_key}",
                    "accept": "text/event-stream",
                    "content-type": "application/json",
                },
                options.get("headers"),
            )

            retry_options: ProviderRetryOptions = {}
            if (max_retries_value := options.get("maxRetries")) is not None:
                retry_options["maxRetries"] = max_retries_value
            if (max_retry_delay_ms_value := options.get("maxRetryDelayMs")) is not None:
                retry_options["maxRetryDelayMs"] = max_retry_delay_ms_value
            if (signal_value := options.get("signal")) is not None:
                retry_options["signal"] = signal_value

            on_response = options.get("onResponse")

            def opened(status: int, response_headers: dict[str, str]) -> None:
                if on_response is not None:
                    on_response(
                        {"status": status, "headers": response_headers},
                        cast("Model[Any]", model),
                    )

            try:
                opened_stream = await open_sse_stream(
                    url,
                    headers=headers,
                    json_body=payload,
                    signal=options.get("signal"),
                    timeout_ms=options.get("timeoutMs"),
                    on_response=opened,
                    retry_options=retry_options,
                )
            except HttpStatusError as error:
                raise create_pi_messages_response_error(
                    model,
                    url,
                    error.status,
                    error.status_text,
                    error.body,
                ) from error

            async for sse_event in opened_stream:
                data = sse_event.data
                if not data or data.strip() == "[DONE]":
                    continue
                try:
                    pi_event = json.loads(data)
                except ValueError:
                    continue
                if not isinstance(pi_event, dict):
                    continue
                on_provider_stream_event = options.get("onProviderStreamEvent")
                if on_provider_stream_event is not None:
                    await _maybe_await(
                        on_provider_stream_event(pi_event, cast("Model[Any]", model))
                    )
                event = convert_event(pi_event)
                event_stream.push(cast("AssistantMessageEvent", event))
                if event.get("type") in ("done", "error"):
                    return

            raise RuntimeError(
                f"{model['provider']} stream ended without a terminal event"
            )
        except Exception as error:  # noqa: BLE001 - encoded in the stream, like the TS version
            signal = options.get("signal")
            event_stream.push(
                create_error_event(model, error, signal is not None and signal.aborted)
            )
            event_stream.end()

    asyncio.get_running_loop().create_task(run())
    return event_stream


def stream_simple(
    model: Model[Literal["pi-messages"]],
    context: TranscriptContext,
    options: SimpleStreamOptions | None = None,
) -> AssistantMessageEventStream:
    options = options or {}
    extra = cast("PiMessagesOptions", options)
    merged = cast("PiMessagesOptions", dict(options))
    if (reasoning_value := options.get("reasoning")) is not None:
        merged["reasoning"] = reasoning_value
    if tool_choice_value := options.get("toolChoice"):
        merged["toolChoice"] = cast("PiMessagesToolChoice", tool_choice_value)
    if (debug_value := extra.get("debug")) is not None:
        merged["debug"] = debug_value
    return stream(model, context, merged)


async def _maybe_await(value: Any) -> Any:
    if hasattr(value, "__await__"):
        return await value
    return value

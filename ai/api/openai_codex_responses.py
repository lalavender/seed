"""Codex Responses adapter for ChatGPT's backend: JWT account extraction, the
Codex request body, its own retry policy, zstd request compression, and the
Responses stream normalization shared with the OpenAI adapter.

Responses are always carried over the SSE endpoint: Python has no standard
WebSocket client, and adding one would mean a new dependency for a latency
optimization.
ponytail: add a ws transport if the SSE round trip becomes the bottleneck.
"""

import asyncio
import base64
import json
import math
import re
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Literal, TypedDict, cast

import httpx

from ..model.models_thinking import clamp_thinking_level
from ..types import (
    AssistantMessage,
    Model,
    ProviderHeaders,
    SimpleStreamOptions,
    StreamOptions,
    TranscriptContext,
    Usage,
)
from ..utils.abort_signal import AbortError, AbortSignal
from ..utils.diagnostics import (
    format_thrown_value,
)
from ..utils.error_body import format_provider_error, normalize_provider_error
from ..utils.event_stream import AssistantMessageEventStream
from ..utils.headers import lookup_header
from ..utils.seed_user_agent import get_seed_user_agent
from ..utils.text import get_system_message_text
from ..utils.transcript import (
    get_declared_tools,
    get_initial_system_message,
    resolve_transcript,
    resolve_transcript_tools,
)
from .core.constrained_sampling import create_grammar_tool_input_properties
from .core.simple_options import build_base_options
from .core.transport import HttpStatusError, SseEvent, stream_sse
from .openai_prompt_cache import clamp_open_ai_prompt_cache_key
from .openai_responses_shared import (
    convert_responses_messages,
    convert_responses_tools,
    process_responses_stream,
)

DEFAULT_CODEX_BASE_URL = "https://chatgpt.com/backend-api"
JWT_CLAIM_PATH = "https://api.openai.com/auth"
DEFAULT_MAX_RETRIES = 0
BASE_DELAY_MS = 1000
DEFAULT_MAX_RETRY_DELAY_MS = 60_000
DEFAULT_WEBSOCKET_CONNECT_TIMEOUT_MS = 15_000
REQUEST_COMPRESSION_ZSTD_LEVEL = 3
CODEX_TOOL_CALL_PROVIDERS = {"openai", "openai-codex", "opencode"}
WEBSOCKET_MESSAGE_TOO_BIG_CLOSE_CODE = 1009
WEBSOCKET_CONNECTION_LIMIT_REACHED_CODE = "websocket_connection_limit_reached"
PREVIOUS_RESPONSE_NOT_FOUND_CODE = "previous_response_not_found"
OPENAI_BETA_RESPONSES_WEBSOCKETS = "responses_websockets=2026-02-06"

CODEX_RESPONSE_STATUSES = {
    "completed",
    "incomplete",
    "failed",
    "cancelled",
    "queued",
    "in_progress",
}

type CodexResponseStatus = Literal[
    "completed", "incomplete", "failed", "cancelled", "queued", "in_progress"
]
type CodexServiceTier = str


class OpenAICodexResponsesOptions(StreamOptions, total=False):
    reasoningEffort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]
    reasoningSummary: Literal["auto", "concise", "detailed", "off", "on"]
    serviceTier: CodexServiceTier
    textVerbosity: Literal["low", "medium", "high"]
    toolChoice: Literal["auto", "none", "required"]


class RequestBody(TypedDict):
    model: str
    store: bool
    stream: bool
    instructions: str
    input: list[dict[str, Any]]
    tool_choice: str
    parallel_tool_calls: bool


class OpenAICodexWebSocketDebugStats(TypedDict, total=False):
    """Debug counters for the WebSocket transport (unused by this port)."""

    connections: int
    failures: int
    sseFallbacks: int


class CodexApiError(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        payload: dict[str, Any] | None = None,
        cause: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.name = "CodexApiError"
        self.code = code
        self.payload = payload
        self.cause = cause


class CodexProtocolError(Exception):
    def __init__(
        self,
        message: str,
        *,
        payload: Any = None,
        cause: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.name = "CodexProtocolError"
        self.payload = payload
        self.cause = cause


class ProviderStreamEventCallbackError(Exception):
    def __init__(self, cause: BaseException) -> None:
        super().__init__(format_thrown_value(cause))
        self.name = "ProviderStreamEventCallbackError"
        self.cause = cause


class RetryDelayExceededError(Exception):
    pass


def _create_output(model: Model[Literal["openai-codex-responses"]]) -> AssistantMessage:
    return {
        "role": "assistant",
        "content": [],
        "api": "openai-codex-responses",
        "provider": model["provider"],
        "model": model["id"],
        "usage": {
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
        },
        "stopReason": "pending",
        "timestamp": int(time.time() * 1000),
    }


def assert_successful_output(output: AssistantMessage) -> None:
    if output["stopReason"] == "pending":
        raise RuntimeError("Codex stream ended without a stop reason")
    if output["stopReason"] in ("error", "aborted"):
        raise RuntimeError(output.get("errorMessage") or "An unknown error occurred")


def is_terminal_rate_limit_error(error_text: str) -> bool:
    return (
        re.search(
            r"GoUsageLimitError|FreeUsageLimitError|Monthly usage limit reached|"
            r"available balance|insufficient_quota|out of budget|quota exceeded|billing",
            error_text,
            re.IGNORECASE,
        )
        is not None
    )


def is_retryable_error(status: int, error_text: str) -> bool:
    if status == 429 and is_terminal_rate_limit_error(error_text):
        return False
    if status in (429, 500, 502, 503, 504):
        return True
    return (
        re.search(
            r"rate.?limit|overloaded|service.?unavailable|upstream.?connect|connection.?refused",
            error_text,
            re.IGNORECASE,
        )
        is not None
    )


def get_retry_after_delay_ms(headers: dict[str, str] | None) -> float | None:
    retry_after_ms = lookup_header(headers, "retry-after-ms")
    if retry_after_ms is not None:
        try:
            return max(0.0, float(retry_after_ms))
        except ValueError:
            pass

    retry_after = lookup_header(headers, "retry-after")
    if not retry_after:
        return None
    try:
        return max(0.0, float(retry_after) * 1000)
    except ValueError:
        pass
    try:
        parsed = parsedate_to_datetime(retry_after)
    except TypeError, ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return max(0.0, parsed.timestamp() * 1000 - datetime.now(UTC).timestamp() * 1000)


def normalize_timeout_ms(value: float | None) -> float | None:
    if value is None:
        return None
    if value < 0:
        raise RuntimeError(f"Invalid timeoutMs: {value}")
    return float(value)


def validate_retry_delay_ms(
    delay_ms: float, options: StreamOptions | None = None
) -> float:
    max_retry_delay_ms = (options or {}).get("maxRetryDelayMs")
    if max_retry_delay_ms is None:
        max_retry_delay_ms = DEFAULT_MAX_RETRY_DELAY_MS
    if max_retry_delay_ms > 0 and delay_ms > max_retry_delay_ms:
        raise RetryDelayExceededError(
            f"Server requested {_ceil(delay_ms / 1000)}s retry delay "
            f"(max: {_ceil(max_retry_delay_ms / 1000)}s)"
        )
    return delay_ms


def _ceil(value: float) -> int:
    return math.ceil(value)


async def _sleep(ms: float, signal: AbortSignal | None) -> None:
    if signal is not None and signal.aborted:
        raise RuntimeError("Request was aborted")
    task = asyncio.ensure_future(asyncio.sleep(max(0, ms) / 1000))
    if signal is None:
        await task
        return
    try:
        await _race_abort(task, signal)
    except AbortError:
        task.cancel()
        raise RuntimeError("Request was aborted") from None


async def _race_abort(task: asyncio.Future[Any], signal: AbortSignal) -> Any:
    aborted = asyncio.get_running_loop().create_future()

    def on_abort() -> None:
        if not aborted.done():
            aborted.set_result(None)

    signal.add_event_listener("abort", on_abort, once=True)
    try:
        done, _pending = await asyncio.wait(
            {task, aborted}, return_when=asyncio.FIRST_COMPLETED
        )
        if task in done:
            return await task
        raise AbortError()
    finally:
        signal.remove_event_listener("abort", on_abort)


def compress_request_body_zstd(body_json: str) -> bytes | None:
    """The zstd-compressed body, or None when this runtime has none."""
    try:
        from compression import zstd  # 可选的 zstd 支持
    except ImportError:
        return None
    try:
        return zstd.compress(body_json.encode(), level=REQUEST_COMPRESSION_ZSTD_LEVEL)
    except Exception:  # noqa: BLE001 - compression is an optimization
        return None


def stream(
    model: Model[Literal["openai-codex-responses"]],
    context: TranscriptContext,
    options: OpenAICodexResponsesOptions | None = None,
) -> AssistantMessageEventStream:
    options = options or {}
    event_stream = AssistantMessageEventStream()
    compat = model.get("compat") or {}
    normalized_context = resolve_transcript(
        context, compat.get("supportsMidConvoSystemMessages")
    )

    async def run() -> None:
        output = _create_output(model)
        try:
            api_key = options.get("apiKey")
            if not api_key:
                raise RuntimeError(f"No API key for provider: {model['provider']}")

            account_id = extract_account_id(api_key)
            grammar_tool_input_properties = create_grammar_tool_input_properties(
                get_declared_tools(normalized_context["messages"]),
                bool(compat.get("supportsOpenAIGrammarTools")),
            )
            cache_session_id = (
                None
                if options.get("cacheRetention") == "none"
                else options.get("sessionId")
            )
            codex_session_id = clamp_open_ai_prompt_cache_key(cache_session_id)
            body = build_request_body(
                model,
                normalized_context,
                options,
                codex_session_id,
                grammar_tool_input_properties,
            )
            on_payload = options.get("onPayload")
            if on_payload is not None:
                next_body = await _maybe_await(
                    on_payload(body, cast("Model[Any]", model))
                )
                if next_body is not None:
                    body = next_body

            sse_headers = build_sse_headers(
                model.get("headers"),
                options.get("headers"),
                account_id,
                api_key,
                codex_session_id,
            )
            body_json = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
            http_timeout_ms = normalize_timeout_ms(options.get("timeoutMs"))
            on_response = options.get("onResponse")

            compressed_body = compress_request_body_zstd(body_json)
            if compressed_body is not None:
                sse_headers["content-encoding"] = "zstd"
            sse_body = (
                compressed_body if compressed_body is not None else body_json.encode()
            )

            url = resolve_codex_url(model.get("baseUrl"))
            signal = options.get("signal")
            max_retries = options.get("maxRetries")
            if max_retries is None:
                max_retries = DEFAULT_MAX_RETRIES
            start_emitted = {"value": False}
            opened: tuple[Any, SseEvent | None] | None = None
            last_error: BaseException | None = None

            for attempt in range(max_retries + 1):
                if signal is not None and signal.aborted:
                    raise RuntimeError("Request was aborted")
                try:

                    def opened_headers(
                        status: int, response_headers: dict[str, str]
                    ) -> None:
                        if on_response is not None:
                            on_response(
                                {"status": status, "headers": response_headers},
                                cast("Model[Any]", model),
                            )

                    opened = await _open_codex_stream(
                        url,
                        sse_headers,
                        sse_body,
                        http_timeout_ms,
                        signal,
                        opened_headers,
                    )
                except HttpStatusError as error:
                    if on_response is not None:
                        on_response(
                            {"status": error.status, "headers": error.headers},
                            cast("Model[Any]", model),
                        )
                    if attempt < max_retries and is_retryable_error(
                        error.status, error.body
                    ):
                        retry_after_delay_ms = get_retry_after_delay_ms(error.headers)
                        delay_ms = (
                            BASE_DELAY_MS * 2**attempt
                            if retry_after_delay_ms is None
                            else validate_retry_delay_ms(retry_after_delay_ms, options)
                        )
                        await _sleep(delay_ms, signal)
                        continue
                    info = await parse_error_response(
                        error.status, error.status_text, error.body
                    )
                    raise RuntimeError(
                        info.get("friendlyMessage") or info["message"]
                    ) from error
                except httpx.TimeoutException as error:
                    if http_timeout_ms is not None and http_timeout_ms > 0:
                        raise RuntimeError(
                            f"Codex SSE response headers timed out after {_int(http_timeout_ms)}ms"
                        ) from error
                    raise
                except Exception as error:
                    last_error = error
                    if (
                        attempt < max_retries
                        and not isinstance(error, RetryDelayExceededError)
                        and "usage limit" not in str(error)
                    ):
                        await _sleep(BASE_DELAY_MS * 2**attempt, signal)
                        continue
                    raise
                else:
                    break

            if opened is None:
                raise (
                    last_error
                    if last_error is not None
                    else RuntimeError("Failed after retries")
                )

            generator, first = opened
            if not start_emitted["value"]:
                start_emitted["value"] = True
                event_stream.push({"type": "start", "partial": cast("Any", output)})

            events = parse_sse(_chain_events(generator, first), signal)
            await process_stream(
                events,
                output,
                event_stream,
                model,
                grammar_tool_input_properties,
                options,
            )

            if signal is not None and signal.aborted:
                raise RuntimeError("Request was aborted")
            assert_successful_output(output)
            event_stream.push(
                {
                    "type": "done",
                    "reason": cast("Any", output["stopReason"]),
                    "message": cast("Any", output),
                }
            )
            event_stream.end()
        except Exception as error:  # noqa: BLE001 - encoded in the stream, like the TS version
            for block in output["content"]:
                cast("dict[str, Any]", block).pop("partialJson", None)
                cast("dict[str, Any]", block).pop("customInput", None)
            signal = options.get("signal")
            output["stopReason"] = (
                "aborted" if signal is not None and signal.aborted else "error"
            )
            output["errorMessage"] = format_provider_error(
                normalize_provider_error(error)
            )
            event_stream.push(
                {
                    "type": "error",
                    "reason": "aborted"
                    if output["stopReason"] == "aborted"
                    else "error",
                    "error": cast("Any", output),
                }
            )
            event_stream.end()

    asyncio.get_running_loop().create_task(run())
    return event_stream


def _int(value: float) -> int:
    return int(value)


def _chain_events(
    generator: AsyncIterator[SseEvent], first: SseEvent | None
) -> AsyncIterator[SseEvent]:
    async def chained() -> AsyncIterator[SseEvent]:
        if first is not None:
            yield first
        async for event in generator:
            yield event

    return chained()


async def _open_codex_stream(
    url: str,
    headers: dict[str, str],
    body: bytes,
    http_timeout_ms: float | None,
    signal: AbortSignal | None,
    on_open: Callable[[int, dict[str, str]], None],
) -> tuple[AsyncIterator[SseEvent], SseEvent | None]:
    generator = stream_sse(
        "POST",
        url,
        headers=headers,
        content=body,
        signal=signal,
        timeout_ms=http_timeout_ms
        if http_timeout_ms and http_timeout_ms > 0
        else 10 * 60_000,
        on_open=on_open,
    )
    try:
        first = await generator.__anext__()
    except StopAsyncIteration:
        first = None
    except BaseException:
        await cast("Any", generator).aclose()
        raise
    return generator, first


def stream_simple(
    model: Model[Literal["openai-codex-responses"]],
    context: TranscriptContext,
    options: SimpleStreamOptions | None = None,
) -> AssistantMessageEventStream:
    options = options or {}
    api_key = options.get("apiKey")
    if not api_key:
        raise RuntimeError(f"No API key for provider: {model['provider']}")

    base = cast(
        "OpenAICodexResponsesOptions",
        {
            **build_base_options(model, context, options, api_key),
            "toolChoice": options.get("toolChoice"),
        },
    )
    requested_reasoning = options.get("reasoning")
    clamped_reasoning = (
        clamp_thinking_level(model, requested_reasoning)
        if requested_reasoning
        else None
    )
    base["reasoningEffort"] = cast(
        "Any", None if clamped_reasoning == "off" else clamped_reasoning
    )
    return stream(model, context, base)


def build_request_body(
    model: Model[Literal["openai-codex-responses"]],
    context: TranscriptContext,
    options: OpenAICodexResponsesOptions | None = None,
    cache_session_id: str | None = None,
    grammar_tool_input_properties: dict[str, str] | None = None,
) -> dict[str, Any]:
    options = options or {}
    compat = model.get("compat") or {}
    supports_strict_mode = compat.get("supportsStrictMode")
    if supports_strict_mode is None:
        supports_strict_mode = True
    supports_open_ai_grammar_tools = bool(compat.get("supportsOpenAIGrammarTools"))
    supports_additional_tools = bool(compat.get("supportsAdditionalTools"))
    supports_tool_search = bool(compat.get("supportsToolSearch"))
    grammar = grammar_tool_input_properties
    if grammar is None:
        grammar = create_grammar_tool_input_properties(
            get_declared_tools(context["messages"]), supports_open_ai_grammar_tools
        )
    transcript_tools = resolve_transcript_tools(
        context["messages"],
        "additions" if supports_additional_tools or supports_tool_search else "none",
    )
    messages = convert_responses_messages(
        cast("Model[Any]", model),
        context,
        CODEX_TOOL_CALL_PROVIDERS,
        {
            "includeSystemPrompt": False,
            "grammarToolInputProperties": grammar,
            "supportsMidConvoSystemMessages": bool(
                compat.get("supportsMidConvoSystemMessages")
            ),
            "supportsAdditionalTools": supports_additional_tools,
            "supportsToolSearch": supports_tool_search,
            "toolOptions": {
                "strict": None,
                "supportsStrictMode": supports_strict_mode,
                "supportsOpenAIGrammarTools": supports_open_ai_grammar_tools,
            },
        },
    )

    initial_system_message = get_initial_system_message(context["messages"])
    instructions = (
        get_system_message_text(initial_system_message)
        if initial_system_message
        else ""
    )
    body: dict[str, Any] = {
        "model": model["id"],
        "store": False,
        "stream": True,
        "instructions": instructions or "You are a helpful assistant.",
        "input": messages,
        "text": {"verbosity": options.get("textVerbosity") or "low"},
        "include": ["reasoning.encrypted_content"],
        "tool_choice": options.get("toolChoice") or "auto",
        "parallel_tool_calls": True,
    }
    if cache_session_id is not None:
        body["prompt_cache_key"] = cache_session_id

    if (temperature_value := options.get("temperature")) is not None:
        body["temperature"] = temperature_value

    if (service_tier_value := options.get("serviceTier")) is not None:
        body["service_tier"] = service_tier_value

    request_tools = transcript_tools["requestTools"]
    if request_tools:
        body["tools"] = convert_responses_tools(
            request_tools,
            {
                "strict": None,
                "supportsStrictMode": supports_strict_mode,
                "supportsOpenAIGrammarTools": supports_open_ai_grammar_tools,
            },
        )

    effort_map = model.get("thinkingLevelMap")
    requested_effort = options.get("reasoningEffort")
    if requested_effort is not None:
        effort: Any
        if requested_effort == "none":
            if effort_map is not None and "off" in effort_map:
                effort = effort_map["off"]
            else:
                effort = "none"
        else:
            mapped = (
                effort_map.get(requested_effort) if effort_map is not None else None
            )
            effort = requested_effort if mapped is None else mapped
        if effort is not None:
            body["reasoning"] = {
                "effort": effort,
                "summary": options.get("reasoningSummary") or "auto",
            }
    elif model.get("reasoning") and (
        effort_map is None or effort_map.get("off") is not None
    ):
        off = effort_map.get("off") if effort_map is not None else None
        body["reasoning"] = {"effort": off if off is not None else "none"}

    return body


def get_service_tier_cost_multiplier(
    model: Model[Literal["openai-codex-responses"]], service_tier: str | None
) -> float:
    if service_tier == "flex":
        return 0.5
    if service_tier == "priority":
        return 2.5 if model["id"] == "gpt-5.5" else 2.0
    return 1.0


def apply_service_tier_pricing(
    usage: Usage,
    service_tier: str | None,
    model: Model[Literal["openai-codex-responses"]],
) -> None:
    multiplier = get_service_tier_cost_multiplier(model, service_tier)
    if multiplier == 1:
        return
    cost = usage["cost"]
    cost["input"] *= multiplier
    cost["output"] *= multiplier
    cost["cacheRead"] *= multiplier
    cost["cacheWrite"] *= multiplier
    cost["total"] = (
        cost["input"] + cost["output"] + cost["cacheRead"] + cost["cacheWrite"]
    )


def resolve_codex_service_tier(
    response_service_tier: str | None, request_service_tier: str | None
) -> str | None:
    if response_service_tier == "default" and request_service_tier in (
        "flex",
        "priority",
    ):
        return request_service_tier
    return (
        response_service_tier
        if response_service_tier is not None
        else request_service_tier
    )


def resolve_codex_url(base_url: str | None) -> str:
    raw = base_url if base_url and base_url.strip() else DEFAULT_CODEX_BASE_URL
    normalized = raw.rstrip("/")
    if normalized.endswith("/codex/responses"):
        return normalized
    if normalized.endswith("/codex"):
        return f"{normalized}/responses"
    return f"{normalized}/codex/responses"


def resolve_codex_web_socket_url(base_url: str | None) -> str:
    url = resolve_codex_url(base_url)
    if url.startswith("https:"):
        return "wss:" + url[len("https:") :]
    if url.startswith("http:"):
        return "ws:" + url[len("http:") :]
    return url


async def process_stream(
    events: AsyncIterator[dict[str, Any]],
    output: AssistantMessage,
    event_stream: AssistantMessageEventStream,
    model: Model[Literal["openai-codex-responses"]],
    grammar_tool_input_properties: dict[str, str],
    options: OpenAICodexResponsesOptions,
) -> None:
    def apply_pricing(usage: Usage, service_tier: str | None) -> None:
        apply_service_tier_pricing(usage, service_tier, model)

    await process_responses_stream(
        map_codex_events(events, output, model, options.get("onProviderStreamEvent")),
        output,
        event_stream,
        cast("Model[Any]", model),
        {
            "serviceTier": options.get("serviceTier"),
            "grammarToolInputProperties": grammar_tool_input_properties,
            "resolveServiceTier": resolve_codex_service_tier,
            "applyServiceTierPricing": apply_pricing,
        },
    )


def is_codex_non_transport_error(error: BaseException) -> bool:
    return isinstance(
        error,
        (CodexApiError, CodexProtocolError, ProviderStreamEventCallbackError),
    )


def is_web_socket_connection_limit_reached_error(error: BaseException) -> bool:
    return (
        isinstance(error, CodexApiError)
        and error.code == WEBSOCKET_CONNECTION_LIMIT_REACHED_CODE
    )


def is_previous_response_not_found_error(error: BaseException) -> bool:
    return (
        isinstance(error, CodexApiError)
        and error.code == PREVIOUS_RESPONSE_NOT_FOUND_CODE
    )


def extract_codex_event_error(
    event: dict[str, Any],
) -> tuple[str | None, str | None]:
    nested = event.get("error") if isinstance(event.get("error"), dict) else None
    code = (
        event.get("code")
        if isinstance(event.get("code"), str)
        else nested.get("code")
        if isinstance(nested, dict) and isinstance(nested.get("code"), str)
        else None
    )
    message = (
        event.get("message")
        if isinstance(event.get("message"), str)
        else nested.get("message")
        if isinstance(nested, dict) and isinstance(nested.get("message"), str)
        else None
    )
    return cast("str | None", code), cast("str | None", message)


async def map_codex_events(
    events: AsyncIterator[dict[str, Any]],
    output: AssistantMessage,
    model: Model[Literal["openai-codex-responses"]],
    on_provider_stream_event: Callable[..., Any] | None,
) -> AsyncIterator[dict[str, Any]]:
    async for event in events:
        try:
            if on_provider_stream_event is not None:
                await _maybe_await(on_provider_stream_event(event, model))
        except Exception as error:
            raise ProviderStreamEventCallbackError(error) from error
        event_type = event.get("type")
        if not isinstance(event_type, str):
            continue

        if event_type == "error":
            code, message = extract_codex_event_error(event)
            raise CodexApiError(
                f"Codex error: {message or code or json.dumps(event)}",
                code=code,
                payload=event,
            )

        if event_type == "response.failed":
            response = event.get("response")
            response_error = (
                response.get("error") if isinstance(response, dict) else None
            )
            code = (
                response_error.get("code") if isinstance(response_error, dict) else None
            )
            message = (
                response_error.get("message")
                if isinstance(response_error, dict)
                else None
            )
            raise CodexApiError(
                message or "Codex response failed", code=code, payload=event
            )

        if event_type in ("response.done", "response.completed", "response.incomplete"):
            response = event.get("response")
            if isinstance(response, dict):
                end_turn = response.get("end_turn")
                if isinstance(end_turn, bool):
                    cast("dict[str, Any]", output)["endTurn"] = end_turn
                normalized_response: Any = {
                    **response,
                    "status": normalize_codex_status(response.get("status")),
                }
            else:
                normalized_response = response
            yield {
                **event,
                "type": "response.completed",
                "response": normalized_response,
            }
            return

        yield event


def normalize_codex_status(status: Any) -> CodexResponseStatus | None:
    if not isinstance(status, str):
        return None
    return (
        cast("CodexResponseStatus", status)
        if status in CODEX_RESPONSE_STATUSES
        else None
    )


async def parse_sse(
    events: AsyncIterator[SseEvent], signal: AbortSignal | None
) -> AsyncIterator[dict[str, Any]]:
    async for event in events:
        if signal is not None and signal.aborted:
            raise RuntimeError("Request was aborted")
        data = event.data.strip()
        if not data or data == "[DONE]":
            continue
        try:
            parsed = json.loads(data)
        except ValueError as cause:
            raise CodexProtocolError(
                f"Invalid Codex SSE JSON: {format_thrown_value(cause)}",
                payload=data,
                cause=cause,
            ) from cause
        if not isinstance(parsed, dict):
            raise CodexProtocolError("Invalid Codex SSE event", payload=data)
        yield parsed


async def parse_error_response(
    status: int, status_text: str, raw: str
) -> dict[str, str | None]:
    message = raw or status_text or "Request failed"
    friendly_message: str | None = None

    try:
        parsed = json.loads(raw) if raw else None
    except ValueError:
        parsed = None
    error = parsed.get("error") if isinstance(parsed, dict) else None
    if isinstance(error, dict):
        code = error.get("code") or error.get("type") or ""
        if (
            isinstance(code, str)
            and re.search(
                r"usage_limit_reached|usage_not_included|rate_limit_exceeded",
                code,
                re.IGNORECASE,
            )
            or status == 429
        ):
            plan = (
                f" ({str(error.get('plan_type')).lower()} plan)"
                if error.get("plan_type")
                else ""
            )
            resets_at = error.get("resets_at")
            mins: int | None = None
            if isinstance(resets_at, (int, float)) and not isinstance(resets_at, bool):
                mins = max(0, round((resets_at * 1000 - time.time() * 1000) / 60000))
            when = f" Try again in ~{mins} min." if mins is not None else ""
            friendly_message = (
                f"You have hit your ChatGPT usage limit{plan}.{when}".strip()
            )
        message = error.get("message") or friendly_message or message

    return {"message": message, "friendlyMessage": friendly_message}


def extract_account_id(token: str) -> str:
    try:
        parts = token.split(".")
        if len(parts) != 3:
            raise ValueError("Invalid token")
        padding = "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + padding))
        account_id = (payload or {}).get(JWT_CLAIM_PATH, {}).get("chatgpt_account_id")
        if not account_id:
            raise ValueError("No account ID in token")
        return cast("str", account_id)
    except (ValueError, TypeError, KeyError) as error:
        raise RuntimeError("Failed to extract accountId from token") from error


def _apply_header_overrides(
    headers: dict[str, str], overrides: ProviderHeaders | None
) -> None:
    for key, value in (overrides or {}).items():
        existing = next((name for name in headers if name.lower() == key.lower()), None)
        if existing is not None:
            del headers[existing]
        if value is not None:
            headers[key] = value


def build_base_codex_headers(
    init_headers: dict[str, str] | None,
    additional_headers: ProviderHeaders | None,
    account_id: str,
    token: str,
) -> dict[str, str]:
    headers = dict(init_headers or {})
    _apply_header_overrides(headers, additional_headers)
    headers["Authorization"] = f"Bearer {token}"
    headers["chatgpt-account-id"] = account_id
    headers["originator"] = "seed"
    headers["User-Agent"] = get_seed_user_agent()
    return headers


def build_sse_headers(
    init_headers: dict[str, str] | None,
    additional_headers: ProviderHeaders | None,
    account_id: str,
    token: str,
    session_id: str | None = None,
) -> dict[str, str]:
    headers = build_base_codex_headers(
        init_headers, additional_headers, account_id, token
    )
    headers["OpenAI-Beta"] = "responses=experimental"
    headers["accept"] = "text/event-stream"
    headers["content-type"] = "application/json"
    if session_id:
        headers["session-id"] = session_id
        headers["x-client-request-id"] = session_id
    return headers


def build_web_socket_headers(
    init_headers: dict[str, str] | None,
    additional_headers: ProviderHeaders | None,
    account_id: str,
    token: str,
    request_id: str,
) -> dict[str, str]:
    headers = build_base_codex_headers(
        init_headers, additional_headers, account_id, token
    )
    for name in list(headers):
        if name.lower() in ("accept", "content-type", "openai-beta"):
            del headers[name]
    headers["OpenAI-Beta"] = OPENAI_BETA_RESPONSES_WEBSOCKETS
    headers["x-client-request-id"] = request_id
    headers["session-id"] = request_id
    return headers


def get_open_ai_codex_web_socket_debug_stats(
    session_id: str,
) -> OpenAICodexWebSocketDebugStats | None:
    """No WebSocket transport exists in this port, so there are no stats."""
    return None


def reset_open_ai_codex_web_socket_debug_stats(session_id: str | None = None) -> None:
    return None


def close_open_ai_codex_web_socket_sessions(session_id: str | None = None) -> None:
    return None


async def _maybe_await(value: Any) -> Any:
    if hasattr(value, "__await__"):
        return await value
    return value


__all__ = [
    "CODEX_TOOL_CALL_PROVIDERS",
    "DEFAULT_CODEX_BASE_URL",
    "CodexApiError",
    "CodexProtocolError",
    "OpenAICodexResponsesOptions",
    "OpenAICodexWebSocketDebugStats",
    "ProviderStreamEventCallbackError",
    "apply_service_tier_pricing",
    "assert_successful_output",
    "build_request_body",
    "build_sse_headers",
    "build_web_socket_headers",
    "close_open_ai_codex_web_socket_sessions",
    "compress_request_body_zstd",
    "extract_account_id",
    "get_open_ai_codex_web_socket_debug_stats",
    "get_service_tier_cost_multiplier",
    "map_codex_events",
    "normalize_codex_status",
    "parse_error_response",
    "parse_sse",
    "reset_open_ai_codex_web_socket_debug_stats",
    "resolve_codex_service_tier",
    "resolve_codex_url",
    "resolve_codex_web_socket_url",
    "stream",
    "stream_simple",
]

"""Mistral's native Chat Completions endpoint. Keeps the request/response handling
over ``httpx`` SSE, including the camelCase-to-snake_case wire mapping.
"""

import asyncio
import json
import time
from typing import Any, Literal, TypedDict, cast
from urllib.parse import urlsplit, urlunsplit

from ..model.models_cost import calculate_cost
from ..model.models_thinking import clamp_thinking_level
from ..providers.model_schema import ThinkingLevelMap
from ..types import (
    AssistantMessage,
    AssistantMessageEvent,
    Message,
    Model,
    SimpleStreamOptions,
    StreamOptions,
    Tool,
    TranscriptContext,
)
from ..utils.error_body import MAX_PROVIDER_ERROR_BODY_CHARS
from ..utils.event_stream import AssistantMessageEventStream
from ..utils.hash import short_hash
from ..utils.identity import format_user_agent
from ..utils.json_parse import parse_streaming_json
from ..utils.sanitize_unicode import sanitize_surrogates
from ..utils.text import get_system_message_text, render_system_message_update
from ..utils.transcript import get_current_tools, resolve_transcript
from .core.constrained_sampling import (
    get_json_schema_tool_parameters,
    resolve_json_schema_strict_sampling,
)
from .core.simple_options import build_base_options
from .core.transform_messages import transform_messages
from .core.transport import HttpStatusError, open_sse_stream

MISTRAL_TOOL_CALL_ID_LENGTH = 9
MAX_MISTRAL_ERROR_BODY_CHARS = MAX_PROVIDER_ERROR_BODY_CHARS

type MistralReasoningEffort = Literal["none", "low", "medium", "high", "max"]


class MistralNamedToolChoice(TypedDict):
    type: Literal["function"]
    function: dict[str, str]


type MistralToolChoice = (
    Literal["auto", "none", "any", "required"] | MistralNamedToolChoice
)


class MistralOptions(StreamOptions, total=False):
    toolChoice: MistralToolChoice
    promptMode: Literal["reasoning"]
    reasoningEffort: MistralReasoningEffort


class MistralTextChunk(TypedDict):
    type: Literal["text"]
    text: str


class MistralImageChunk(TypedDict):
    type: Literal["image_url"]
    imageUrl: str


class MistralThinkingChunk(TypedDict):
    type: Literal["thinking"]
    thinking: list[MistralTextChunk]


type MistralContentChunk = MistralTextChunk | MistralImageChunk | MistralThinkingChunk


class MistralRequestToolCall(TypedDict):
    id: str
    type: Literal["function"]
    function: dict[str, str]
    index: int


class MistralChatMessage(TypedDict, total=False):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | list[Any]
    toolCalls: list[MistralRequestToolCall]
    toolCallId: str
    name: str
    prefix: bool


class MistralChatPayload(TypedDict, total=False):
    model: str
    stream: bool
    messages: list[MistralChatMessage]
    tools: list[dict[str, Any]]
    temperature: float
    maxTokens: int
    toolChoice: MistralToolChoice
    promptMode: Literal["reasoning"]
    reasoningEffort: MistralReasoningEffort
    promptCacheKey: str


def stream(
    model: Model[Literal["mistral-conversations"]],
    context: TranscriptContext,
    options: MistralOptions | None = None,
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

            normalize_mistral_tool_call_id = create_mistral_tool_call_id_normalizer()
            transformed_messages = transform_messages(
                normalized_context["messages"],
                cast("Model[Any]", model),
                lambda id, _model, _message: normalize_mistral_tool_call_id(id),
            )

            payload = build_chat_payload(
                model, normalized_context, transformed_messages, options
            )
            on_payload = options.get("onPayload")
            if on_payload is not None:
                next_payload = await _maybe_await(
                    on_payload(payload, cast("Model[Any]", model))
                )
                if next_payload is not None:
                    payload = next_payload

            opened_stream = await request_mistral_stream(
                model, payload, api_key, options
            )
            event_stream.push({"type": "start", "partial": cast("Any", output)})
            await consume_chat_stream(
                model,
                output,
                event_stream,
                opened_stream,
                options.get("onProviderStreamEvent"),
            )

            signal = options.get("signal")
            if signal is not None and signal.aborted:
                raise RuntimeError("Request was aborted")
            if output["stopReason"] == "pending":
                raise RuntimeError("Mistral stream ended without a finish reason")
            if output["stopReason"] in ("aborted", "error"):
                raise RuntimeError(
                    output.get("errorMessage") or "An unknown error occurred"
                )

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
                # partialArgs is only a streaming scratch buffer; never persist it.
                cast("dict[str, Any]", block).pop("partialArgs", None)
            signal = options.get("signal")
            output["stopReason"] = (
                "aborted" if signal is not None and signal.aborted else "error"
            )
            output["errorMessage"] = format_mistral_error(error)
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


def stream_simple(
    model: Model[Literal["mistral-conversations"]],
    context: TranscriptContext,
    options: SimpleStreamOptions | None = None,
) -> AssistantMessageEventStream:
    options = options or {}
    api_key = options.get("apiKey")
    if not api_key:
        raise RuntimeError(f"No API key for provider: {model['provider']}")

    base = cast(
        "MistralOptions",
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
    reasoning = None if clamped_reasoning == "off" else clamped_reasoning
    # Models with a thinking level map use `reasoning_effort`; other reasoning
    # models use `prompt_mode`.
    effort_map: ThinkingLevelMap | None = (
        model.get("thinkingLevelMap") if model.get("reasoning") else None
    )
    reasoning_effort: str | None = None
    if effort_map is not None:
        if reasoning:
            reasoning_effort = effort_map.get(reasoning) or "high"
        else:
            reasoning_effort = effort_map.get("off")

    base["promptMode"] = cast(
        "Any",
        "reasoning"
        if model.get("reasoning") and not effort_map and reasoning
        else None,
    )
    base["reasoningEffort"] = cast("Any", reasoning_effort)
    return stream(model, context, base)


def _create_output(
    model: Model[Literal["mistral-conversations"]],
) -> AssistantMessage:
    return {
        "role": "assistant",
        "content": [],
        "api": model["api"],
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


def _maybe_await(value: Any) -> Any:
    async def resolve() -> Any:
        if hasattr(value, "__await__"):
            return await value
        return value

    return resolve()


def create_mistral_tool_call_id_normalizer() -> Any:
    id_map: dict[str, str] = {}
    reverse_map: dict[str, str] = {}

    def normalize(id: str) -> str:
        existing = id_map.get(id)
        if existing:
            return existing
        attempt = 0
        while True:
            candidate = derive_mistral_tool_call_id(id, attempt)
            owner = reverse_map.get(candidate)
            if not owner or owner == id:
                id_map[id] = candidate
                reverse_map[candidate] = id
                return candidate
            attempt += 1

    return normalize


def derive_mistral_tool_call_id(id: str, attempt: int) -> str:
    normalized = "".join(char for char in id if char.isalnum() and char.isascii())
    if attempt == 0 and len(normalized) == MISTRAL_TOOL_CALL_ID_LENGTH:
        return normalized
    seed_base = normalized or id
    seed = seed_base if attempt == 0 else f"{seed_base}:{attempt}"
    return "".join(
        char for char in short_hash(seed) if char.isalnum() and char.isascii()
    )[:MISTRAL_TOOL_CALL_ID_LENGTH]


def format_mistral_error(error: BaseException) -> str:
    status_code = getattr(error, "status", None)
    body = getattr(error, "body", None)
    body_text = body.strip() if isinstance(body, str) else None
    if isinstance(status_code, int) and body_text:
        return (
            f"Mistral API error ({status_code}): "
            f"{truncate_error_text(body_text, MAX_MISTRAL_ERROR_BODY_CHARS)}"
        )
    if isinstance(status_code, int):
        return f"Mistral API error ({status_code}): {error}"
    return str(error) or type(error).__name__


def truncate_error_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return f"{text[:max_chars]}... [truncated {len(text) - max_chars} chars]"


async def request_mistral_stream(
    model: Model[Literal["mistral-conversations"]],
    payload: MistralChatPayload,
    api_key: str,
    options: MistralOptions,
) -> Any:
    url = _chat_completions_url(model["baseUrl"])
    headers = build_mistral_headers(model, api_key, options)
    on_response = options.get("onResponse")

    def opened(status: int, response_headers: dict[str, str]) -> None:
        if on_response is not None:
            on_response(
                {"status": status, "headers": response_headers},
                cast("Model[Any]", model),
            )

    retry_options: dict[str, Any] = {}
    if (max_retries_value := options.get("maxRetries")) is not None:
        retry_options["maxRetries"] = max_retries_value
    if (max_retry_delay_ms_value := options.get("maxRetryDelayMs")) is not None:
        retry_options["maxRetryDelayMs"] = max_retry_delay_ms_value
    if (signal_value := options.get("signal")) is not None:
        retry_options["signal"] = signal_value

    try:
        return await open_sse_stream(
            url,
            headers=headers,
            json_body=to_mistral_wire_payload(payload),
            signal=options.get("signal"),
            timeout_ms=options.get("timeoutMs") or 60_000,
            on_response=opened,
            retry_options=cast("Any", retry_options),
        )
    except HttpStatusError as error:
        # The TS implementation reports the failing response before throwing.
        if on_response is not None:
            on_response(
                {"status": error.status, "headers": error.headers},
                cast("Model[Any]", model),
            )
        raise


def _chat_completions_url(base_url: str) -> str:
    parts = urlsplit(base_url)
    path = parts.path.rstrip("/")
    return urlunsplit(
        (parts.scheme, parts.netloc, f"{path}/v1/chat/completions", parts.query, "")
    )


def build_mistral_headers(
    model: Model[Literal["mistral-conversations"]],
    api_key: str,
    options: MistralOptions | None = None,
) -> dict[str, str]:
    headers: dict[str, str] = {
        "User-Agent": format_user_agent(),
        "accept": "text/event-stream",
        "authorization": f"Bearer {api_key}",
        "content-type": "application/json",
    }
    apply_mistral_header_overrides(headers, model.get("headers"))
    apply_mistral_header_overrides(headers, options.get("headers") if options else None)

    options_headers = options.get("headers") if options else None
    has_explicit_affinity = has_mistral_header_override(
        model.get("headers"), "x-affinity"
    ) or has_mistral_header_override(options_headers, "x-affinity")
    session_id_value = options.get("sessionId") if options else None
    if (
        should_use_prompt_caching(options)
        and not has_explicit_affinity
        and session_id_value is not None
    ):
        headers["x-affinity"] = session_id_value

    return headers


def apply_mistral_header_overrides(
    headers: dict[str, str], overrides: Any = None
) -> None:
    """Set or (for a None value) remove headers, case-insensitively."""
    for name, value in (overrides or {}).items():
        existing = next((key for key in headers if key.lower() == name.lower()), None)
        if existing is not None:
            del headers[existing]
        if value is not None:
            headers[name] = value


def has_mistral_header_override(overrides: Any, target: str) -> bool:
    return bool(overrides) and any(name.lower() == target for name in overrides)


def to_mistral_wire_payload(payload: MistralChatPayload) -> dict[str, Any]:
    wire_payload: dict[str, Any] = dict(payload)
    for source, target in (
        ("topP", "top_p"),
        ("maxTokens", "max_tokens"),
        ("randomSeed", "random_seed"),
        ("responseFormat", "response_format"),
        ("toolChoice", "tool_choice"),
        ("presencePenalty", "presence_penalty"),
        ("frequencyPenalty", "frequency_penalty"),
        ("parallelToolCalls", "parallel_tool_calls"),
        ("reasoningEffort", "reasoning_effort"),
        ("promptMode", "prompt_mode"),
        ("promptCacheKey", "prompt_cache_key"),
        ("safePrompt", "safe_prompt"),
    ):
        remap_mistral_property(wire_payload, source, target)
    wire_payload["messages"] = [
        to_mistral_wire_message(message) for message in payload.get("messages") or []
    ]

    response_format = wire_payload.get("response_format")
    if is_mistral_record(response_format):
        wire_response_format = dict(cast("dict[str, Any]", response_format))
        remap_mistral_property(wire_response_format, "jsonSchema", "json_schema")
        json_schema = wire_response_format.get("json_schema")
        if is_mistral_record(json_schema):
            wire_json_schema = dict(cast("dict[str, Any]", json_schema))
            remap_mistral_property(wire_json_schema, "schemaDefinition", "schema")
            wire_response_format["json_schema"] = wire_json_schema
        wire_payload["response_format"] = wire_response_format

    return wire_payload


def to_mistral_wire_message(message: MistralChatMessage) -> dict[str, Any]:
    wire_message: dict[str, Any] = dict(message)
    remap_mistral_property(wire_message, "toolCalls", "tool_calls")
    remap_mistral_property(wire_message, "toolCallId", "tool_call_id")
    content = message.get("content")
    if isinstance(content, list):
        wire_message["content"] = [
            to_mistral_wire_content_chunk(chunk) for chunk in content
        ]
    return wire_message


def to_mistral_wire_content_chunk(chunk: Any) -> dict[str, Any]:
    wire_chunk: dict[str, Any] = dict(chunk)
    for source, target in (
        ("imageUrl", "image_url"),
        ("documentUrl", "document_url"),
        ("documentName", "document_name"),
        ("fileId", "file_id"),
        ("referenceIds", "reference_ids"),
        ("inputAudio", "input_audio"),
    ):
        remap_mistral_property(wire_chunk, source, target)
    return wire_chunk


def remap_mistral_property(record: dict[str, Any], source: str, target: str) -> None:
    if source not in record:
        return
    record[target] = record[source]
    del record[source]


def is_mistral_record(value: Any) -> bool:
    return isinstance(value, dict)


async def consume_chat_stream(
    model: Model[Literal["mistral-conversations"]],
    output: AssistantMessage,
    event_stream: AssistantMessageEventStream,
    mistral_stream: Any,
    on_provider_stream_event: Any = None,
) -> None:
    current_block: dict[str, Any] | None = None
    blocks: list[Any] = output["content"]
    tool_blocks_by_key: dict[Any, int] = {}

    def block_index() -> int:
        return len(blocks) - 1

    def finish_current_block(block: dict[str, Any] | None = None) -> None:
        if block is None:
            return
        if block["type"] == "text":
            event_stream.push(
                {
                    "type": "text_end",
                    "contentIndex": block_index(),
                    "content": block["text"],
                    "partial": cast("Any", output),
                }
            )
            return
        if block["type"] == "thinking":
            event_stream.push(
                {
                    "type": "thinking_end",
                    "contentIndex": block_index(),
                    "content": block["thinking"],
                    "partial": cast("Any", output),
                }
            )

    async for sse_event in mistral_stream:
        data = sse_event.data
        if not data or data.strip() == "[DONE]":
            if data.strip() == "[DONE]":
                break
            continue
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        if not isinstance(chunk, dict) or not isinstance(chunk.get("choices"), list):
            raise TypeError("Invalid Mistral streaming event")

        if on_provider_stream_event is not None:
            await _maybe_await(
                on_provider_stream_event(chunk, cast("Model[Any]", model))
            )
        # Mistral's streamed CompletionChunk carries an id field; keep the first one.
        if not output.get("responseId") and chunk.get("id"):
            output["responseId"] = chunk["id"]

        usage = chunk.get("usage")
        if isinstance(usage, dict):
            prompt_tokens = usage.get("prompt_tokens") or 0
            cached_prompt_tokens = get_mistral_cached_prompt_tokens(
                usage, prompt_tokens
            )
            output_usage = output["usage"]
            output_usage["input"] = max(0, prompt_tokens - cached_prompt_tokens)
            output_usage["output"] = usage.get("completion_tokens") or 0
            output_usage["cacheRead"] = cached_prompt_tokens
            output_usage["cacheWrite"] = 0
            output_usage["totalTokens"] = usage.get("total_tokens") or (
                output_usage["input"]
                + output_usage["output"]
                + output_usage["cacheRead"]
                + output_usage["cacheWrite"]
            )
            calculate_cost(cast("Any", model), cast("Any", output_usage))

        choices = chunk["choices"]
        choice = choices[0] if choices else None
        if not isinstance(choice, dict):
            continue

        finish_reason = choice.get("finish_reason")
        if finish_reason:
            output["rawStopReason"] = finish_reason
            mapped = map_chat_stop_reason(finish_reason)
            output["stopReason"] = mapped["stopReason"]
            if error_message_value := mapped.get("errorMessage"):
                output["errorMessage"] = error_message_value

        delta = choice.get("delta") or {}
        content = delta.get("content")
        if content is not None:
            content_items = [content] if isinstance(content, str) else content
            for item in content_items:
                if isinstance(item, str):
                    text_delta = sanitize_surrogates(item)
                    # GLM models send empty content deltas around thinking and tool
                    # calls; opening a block for them splits thinking on replay.
                    if not text_delta:
                        continue
                    if current_block is None or current_block["type"] != "text":
                        finish_current_block(current_block)
                        current_block = {"type": "text", "text": ""}
                        blocks.append(current_block)
                        event_stream.push(
                            {
                                "type": "text_start",
                                "contentIndex": block_index(),
                                "partial": cast("Any", output),
                            }
                        )
                    current_block["text"] += text_delta
                    event_stream.push(
                        {
                            "type": "text_delta",
                            "contentIndex": block_index(),
                            "delta": text_delta,
                            "partial": cast("Any", output),
                        }
                    )
                    continue

                if item.get("type") == "thinking":
                    delta_text = "".join(
                        part.get("text") or "" for part in item.get("thinking") or []
                    )
                    thinking_delta = sanitize_surrogates(delta_text)
                    if not thinking_delta:
                        continue
                    if current_block is None or current_block["type"] != "thinking":
                        finish_current_block(current_block)
                        current_block = {"type": "thinking", "thinking": ""}
                        blocks.append(current_block)
                        event_stream.push(
                            {
                                "type": "thinking_start",
                                "contentIndex": block_index(),
                                "partial": cast("Any", output),
                            }
                        )
                    current_block["thinking"] += thinking_delta
                    event_stream.push(
                        {
                            "type": "thinking_delta",
                            "contentIndex": block_index(),
                            "delta": thinking_delta,
                            "partial": cast("Any", output),
                        }
                    )
                    continue

                if item.get("type") == "text":
                    text_delta = sanitize_surrogates(item.get("text") or "")
                    if not text_delta:
                        continue
                    if current_block is None or current_block["type"] != "text":
                        finish_current_block(current_block)
                        current_block = {"type": "text", "text": ""}
                        blocks.append(current_block)
                        event_stream.push(
                            {
                                "type": "text_start",
                                "contentIndex": block_index(),
                                "partial": cast("Any", output),
                            }
                        )
                    current_block["text"] += text_delta
                    event_stream.push(
                        {
                            "type": "text_delta",
                            "contentIndex": block_index(),
                            "delta": text_delta,
                            "partial": cast("Any", output),
                        }
                    )

        for tool_call in delta.get("tool_calls") or []:
            if current_block is not None:
                finish_current_block(current_block)
                current_block = None
            call_id = (
                tool_call["id"]
                if tool_call.get("id") and tool_call["id"] != "null"
                else derive_mistral_tool_call_id(
                    f"toolcall:{tool_call.get('index', 0)}", 0
                )
            )
            key = tool_call.get("index")
            if key is None:
                key = call_id
            existing_index = tool_blocks_by_key.get(key)
            block: dict[str, Any] | None = None
            if existing_index is not None:
                existing = cast("Any", output["content"][existing_index])
                if isinstance(existing, dict) and existing["type"] == "toolCall":
                    block = cast("dict[str, Any]", existing)

            function = tool_call.get("function") or {}
            if block is None:
                block = {
                    "type": "toolCall",
                    "id": call_id,
                    "name": function.get("name"),
                    "arguments": {},
                    "partialArgs": "",
                }
                cast("list[Any]", output["content"]).append(block)
                tool_blocks_by_key[key] = len(output["content"]) - 1
                event_stream.push(
                    cast(
                        "AssistantMessageEvent",
                        {
                            "type": "toolcall_start",
                            "contentIndex": len(output["content"]) - 1,
                            "partial": cast("Any", output),
                        },
                    )
                )

            arguments = function.get("arguments")
            args_delta = (
                arguments
                if isinstance(arguments, str)
                else json.dumps(
                    arguments or {}, separators=(",", ":"), ensure_ascii=False
                )
            )
            block["partialArgs"] = (block.get("partialArgs") or "") + args_delta
            block["arguments"] = parse_streaming_json(block["partialArgs"])
            event_stream.push(
                cast(
                    "AssistantMessageEvent",
                    {
                        "type": "toolcall_delta",
                        "contentIndex": tool_blocks_by_key[key],
                        "delta": args_delta,
                        "partial": cast("Any", output),
                    },
                )
            )

    finish_current_block(current_block)
    for index in list(tool_blocks_by_key.values()):
        block = cast("Any", output["content"][index])
        if not isinstance(block, dict) or block["type"] != "toolCall":
            continue
        block["arguments"] = parse_streaming_json(block.get("partialArgs"))
        # Finalize in-place and strip the scratch buffer so replay only carries
        # parsed arguments.
        block.pop("partialArgs", None)
        event_stream.push(
            cast(
                "AssistantMessageEvent",
                {
                    "type": "toolcall_end",
                    "contentIndex": index,
                    "toolCall": cast("Any", block),
                    "partial": cast("Any", output),
                },
            )
        )


def get_mistral_cached_prompt_tokens(usage: dict[str, Any], prompt_tokens: int) -> int:
    raw_cached_tokens = (
        (usage.get("promptTokensDetails") or {}).get("cachedTokens")
        if isinstance(usage.get("promptTokensDetails"), dict)
        else None
    )
    candidates = [
        raw_cached_tokens,
        (
            (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
            if isinstance(usage.get("prompt_tokens_details"), dict)
            else None
        ),
        (
            (usage.get("promptTokenDetails") or {}).get("cachedTokens")
            if isinstance(usage.get("promptTokenDetails"), dict)
            else None
        ),
        (
            (usage.get("prompt_token_details") or {}).get("cached_tokens")
            if isinstance(usage.get("prompt_token_details"), dict)
            else None
        ),
        usage.get("numCachedTokens"),
        usage.get("num_cached_tokens"),
    ]
    cached_tokens = next(
        (
            value
            for value in candidates
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        ),
        0,
    )
    return min(prompt_tokens, max(0, int(cached_tokens)))


def build_chat_payload(
    model: Model[Literal["mistral-conversations"]],
    context: TranscriptContext,
    messages: list[Message],
    options: MistralOptions | None = None,
) -> MistralChatPayload:
    options = options or {}
    payload: MistralChatPayload = {
        "model": model["id"],
        "stream": True,
        "messages": to_chat_messages(messages, "image" in model["input"]),
    }

    current_tools = get_current_tools(context["messages"])
    if current_tools:
        payload["tools"] = to_function_tools(current_tools)
    if (temperature_value := options.get("temperature")) is not None:
        payload["temperature"] = temperature_value
    if (max_tokens_value := options.get("maxTokens")) is not None:
        payload["maxTokens"] = max_tokens_value
    if tool_choice_value := options.get("toolChoice"):
        payload["toolChoice"] = cast(
            "MistralToolChoice", map_tool_choice(tool_choice_value)
        )
    if prompt_mode_value := options.get("promptMode"):
        payload["promptMode"] = prompt_mode_value
    if reasoning_effort_value := options.get("reasoningEffort"):
        payload["reasoningEffort"] = reasoning_effort_value
    if should_use_prompt_caching(options):
        session_id_value = options.get("sessionId")
        if session_id_value is not None:
            payload["promptCacheKey"] = session_id_value

    return payload


def should_use_prompt_caching(options: MistralOptions | None) -> bool:
    return bool(
        options is not None
        and options.get("cacheRetention") != "none"
        and options.get("sessionId")
    )


def to_function_tools(tools: list[Tool]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for tool in tools:
        strict = resolve_json_schema_strict_sampling(tool, True)
        result.append(
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool["description"],
                    "parameters": get_json_schema_tool_parameters(tool, strict),
                    "strict": strict if strict is not None else False,
                },
            }
        )
    return result


def to_chat_messages(
    messages: list[Message], supports_images: bool
) -> list[MistralChatMessage]:
    result: list[MistralChatMessage] = []

    for index, message in enumerate(messages):
        if message["role"] == "system":
            text = (
                get_system_message_text(message)
                if index == 0
                else render_system_message_update(message)
            )
            if text:
                result.append({"role": "system", "content": sanitize_surrogates(text)})
            continue

        if message["role"] == "user":
            content = message["content"]
            if isinstance(content, str):
                result.append({"role": "user", "content": sanitize_surrogates(content)})
                continue
            had_images = any(item["type"] == "image" for item in content)
            chunks: list[dict[str, Any]] = []
            for item in content:
                if item["type"] == "text":
                    chunks.append(
                        {"type": "text", "text": sanitize_surrogates(item["text"])}
                    )
                elif supports_images:
                    chunks.append(
                        {
                            "type": "image_url",
                            "imageUrl": f"data:{item['mimeType']};base64,{item['data']}",
                        }
                    )
            if chunks:
                result.append({"role": "user", "content": chunks})
                continue
            if had_images and not supports_images:
                result.append(
                    {
                        "role": "user",
                        "content": "(image omitted: model does not support images)",
                    }
                )
            continue

        if message["role"] == "assistant":
            content_parts: list[dict[str, Any]] = []
            tool_calls: list[MistralRequestToolCall] = []
            for block in message["content"]:
                if block["type"] == "text":
                    if block["text"].strip():
                        content_parts.append(
                            {"type": "text", "text": sanitize_surrogates(block["text"])}
                        )
                    continue
                if block["type"] == "thinking":
                    if block["thinking"].strip():
                        content_parts.append(
                            {
                                "type": "thinking",
                                "thinking": [
                                    {
                                        "type": "text",
                                        "text": sanitize_surrogates(block["thinking"]),
                                    }
                                ],
                            }
                        )
                    continue
                tool_calls.append(
                    {
                        "id": block["id"],
                        "type": "function",
                        "function": {
                            "name": block["name"],
                            "arguments": json.dumps(
                                block.get("arguments") or {},
                                separators=(",", ":"),
                                ensure_ascii=False,
                            ),
                        },
                        "index": 0,
                    }
                )

            assistant_message: MistralChatMessage = {
                "role": "assistant",
                "prefix": False,
            }
            if content_parts:
                assistant_message["content"] = content_parts
            if tool_calls:
                assistant_message["toolCalls"] = tool_calls
            if content_parts or tool_calls:
                result.append(assistant_message)
            continue

        # toolResult
        content = message["content"]
        text_result = "\n".join(
            sanitize_surrogates(part["text"])
            for part in content
            if part["type"] == "text"
        )
        has_images = any(part["type"] == "image" for part in content)
        tool_content: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": build_tool_result_text(
                    text_result,
                    has_images,
                    supports_images,
                    bool(message.get("isError")),
                ),
            }
        ]
        if supports_images:
            for part in content:
                if part["type"] != "image":
                    continue
                tool_content.append(
                    {
                        "type": "image_url",
                        "imageUrl": f"data:{part['mimeType']};base64,{part['data']}",
                    }
                )
        result.append(
            {
                "role": "tool",
                "toolCallId": message["toolCallId"],
                "name": message["toolName"],
                "content": tool_content,
            }
        )

    return result


def build_tool_result_text(
    text: str, has_images: bool, supports_images: bool, is_error: bool
) -> str:
    trimmed = text.strip()
    error_prefix = "[tool error] " if is_error else ""

    if trimmed:
        image_suffix = (
            "\n[tool image omitted: model does not support images]"
            if has_images and not supports_images
            else ""
        )
        return f"{error_prefix}{trimmed}{image_suffix}"

    if has_images:
        if supports_images:
            return (
                "[tool error] (see attached image)"
                if is_error
                else "(see attached image)"
            )
        return (
            "[tool error] (image omitted: model does not support images)"
            if is_error
            else "(image omitted: model does not support images)"
        )

    return "[tool error] (no tool output)" if is_error else "(no tool output)"


def map_tool_choice(choice: MistralToolChoice) -> MistralToolChoice | None:
    if not choice:
        return None
    if isinstance(choice, str):
        return choice
    return {"type": "function", "function": {"name": choice["function"]["name"]}}


def map_chat_stop_reason(reason: str | None) -> dict[str, Any]:
    if reason is None:
        return {"stopReason": "stop"}
    if reason == "stop":
        return {"stopReason": "stop"}
    if reason in ("length", "model_length"):
        return {"stopReason": "length"}
    if reason == "tool_calls":
        return {"stopReason": "toolUse"}
    if reason == "error":
        return {"stopReason": "error", "errorMessage": "Provider stopped with: error"}
    return {"stopReason": "error", "errorMessage": f"Provider stopped with: {reason}"}


__all__ = [
    "MAX_MISTRAL_ERROR_BODY_CHARS",
    "MISTRAL_TOOL_CALL_ID_LENGTH",
    "MistralOptions",
    "MistralReasoningEffort",
    "build_chat_payload",
    "build_mistral_headers",
    "consume_chat_stream",
    "create_mistral_tool_call_id_normalizer",
    "derive_mistral_tool_call_id",
    "format_mistral_error",
    "get_mistral_cached_prompt_tokens",
    "map_chat_stop_reason",
    "map_tool_choice",
    "stream",
    "stream_simple",
    "to_chat_messages",
    "to_function_tools",
    "to_mistral_wire_payload",
]

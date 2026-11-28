"""Amazon Bedrock Converse streaming. The REST request is signed with SigV4 (or
sent with a Bedrock bearer token), the ``vnd.amazon.eventstream`` response is
read directly, and the events are normalized into seed's stream.

``httpx`` honors ``HTTP(S)_PROXY``/``NO_PROXY`` itself, so no proxy-agent layer
is needed here.
"""

import asyncio
import base64
import hashlib
import json
import re
import time
from collections.abc import AsyncIterator
from typing import Any, Literal, TypedDict, cast
from urllib.parse import quote, urlsplit

from ..model.models_cost import calculate_cost
from ..providers.model_schema import CacheRetention, ThinkingLevel
from ..types import (
    AssistantMessageEvent,
    Model,
    ProviderEnv,
    SimpleStreamOptions,
    StreamOptions,
    ThinkingBudgets,
    Tool,
    TranscriptContext,
)
from ..utils.aws_credentials import resolve_aws_credentials, resolve_profile_region
from ..utils.aws_eventstream import decode_event_stream
from ..utils.aws_sigv4 import AwsSigningCredentials, sign_aws_request
from ..utils.diagnostics import append_assistant_message_diagnostic
from ..utils.error_body import normalize_provider_error
from ..utils.event_stream import AssistantMessageEventStream
from ..utils.headers import lookup_header, provider_headers_to_record
from ..utils.json_parse import parse_streaming_json
from ..utils.provider_env import get_provider_env_value
from ..utils.provider_retry import ProviderRetryOptions
from ..utils.sanitize_unicode import sanitize_surrogates
from ..utils.text import get_system_message_text
from ..utils.transcript import (
    collapse_system_messages,
    get_current_tools,
    get_initial_system_message,
    without_initial_system_message,
)
from .core.constrained_sampling import (
    get_json_schema_tool_parameters,
    resolve_json_schema_strict_sampling,
)
from .core.simple_options import (
    adjust_max_tokens_for_thinking,
    build_base_options,
    clamp_max_tokens_to_context,
    clamp_reasoning,
)
from .core.transform_messages import transform_messages
from .core.transport import open_byte_stream

type BedrockThinkingDisplay = Literal["summarized", "omitted"]
type BedrockEffort = Literal["low", "medium", "high", "xhigh", "max"]


#: ``ToolChoice`` value for a specific tool.
class BedrockNamedToolChoice(TypedDict):
    type: Literal["tool"]
    name: str


type BedrockToolChoice = Literal["auto", "any", "none"] | BedrockNamedToolChoice


class BedrockOptions(StreamOptions, total=False):
    region: str
    profile: str
    toolChoice: BedrockToolChoice
    # See https://docs.aws.amazon.com/bedrock/latest/userguide/inference-reasoning.html
    reasoning: ThinkingLevel
    thinkingBudgets: ThinkingBudgets
    # Only supported by Claude 4.x models.
    interleavedThinking: bool
    thinkingDisplay: BedrockThinkingDisplay
    requestMetadata: dict[str, str]
    bearerToken: str


EMPTY_TEXT_PLACEHOLDER = "<empty>"
THINKING_BINDING_CONTROLS_BETA = "thinking-binding-controls-2026-08-01"
#: Matches the placeholder the Anthropic API path uses for redacted thinking.
REDACTED_THINKING_PLACEHOLDER = "[Reasoning redacted]"

BEDROCK_ERROR_PREFIXES = {
    "InternalServerException": "Internal server error",
    "ModelStreamErrorException": "Model stream error",
    "ValidationException": "Validation error",
    "ThrottlingException": "Throttling error",
    "ServiceUnavailableException": "Service unavailable",
}
BEDROCK_DATA_RETENTION_DOCS_URL = (
    "https://docs.aws.amazon.com/bedrock/latest/userguide/data-retention.html"
)
#: Over-long header values are dropped rather than truncated: a truncated request id is not a request id.
MAX_BEDROCK_DIAGNOSTIC_VALUE_CHARS = 200
STREAM_ERROR_EVENTS = {
    "internalServerException": "InternalServerException",
    "modelStreamErrorException": "ModelStreamErrorException",
    "validationException": "ValidationException",
    "throttlingException": "ThrottlingException",
    "serviceUnavailableException": "ServiceUnavailableException",
}


class BedrockServiceError(Exception):
    """A modeled Bedrock exception delivered as an event or HTTP error.

    ``name`` keeps the SDK's exception name so diagnostics and the legacy
    human-readable prefixes stay identical.
    """

    def __init__(self, name: str, message: str) -> None:
        super().__init__(message)
        self.name = name


def stream(
    model: Model[Literal["bedrock-converse-stream"]],
    context: TranscriptContext,
    options: BedrockOptions | None = None,
) -> AssistantMessageEventStream:
    options = options or {}
    event_stream = AssistantMessageEventStream()
    # Bedrock has no mid-conversation system messages; fold them into the leading prompt.
    normalized_context = collapse_system_messages(context)

    async def run() -> None:
        output = _create_output(model)
        blocks: list[dict[str, Any]] = cast("list[dict[str, Any]]", output["content"])

        env = options.get("env")
        # A profile explicitly configured through seed's auth flow must win over
        # ambient AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY, matching the SDK.
        options_profile = options.get("profile") or (env or {}).get("AWS_PROFILE")
        configured_region = get_configured_bedrock_region(options)
        has_ambient_configured_profile = bool(get_provider_env_value("AWS_PROFILE"))
        endpoint_region = get_standard_bedrock_endpoint_region(model.get("baseUrl"))
        use_explicit_endpoint = should_use_explicit_bedrock_endpoint(
            model.get("baseUrl") or "",
            configured_region,
            has_ambient_configured_profile,
        )

        # Resolve bearer token for Bedrock API key auth.
        skip_auth = get_provider_env_value("AWS_BEDROCK_SKIP_AUTH", env) == "1"
        bearer_token = (
            options.get("bearerToken")
            or options.get("apiKey")
            or get_provider_env_value("AWS_BEARER_TOKEN_BEDROCK", env)
        )
        use_bearer_token = bearer_token is not None and not skip_auth

        region = _resolve_region(
            model,
            configured_region,
            endpoint_region,
            use_explicit_endpoint,
            has_ambient_configured_profile,
            env,
        )

        # Kept outside the try so the catch can still correlate a mid-stream failure:
        # exceptions delivered as stream events carry no HTTP metadata of their own.
        response_request_id: dict[str, str | None] = {"value": None}

        try:
            supports_strict_mode = bool(
                (model.get("compat") or {}).get("supportsStrictMode")
            )
            cache_retention = resolve_cache_retention(
                options.get("cacheRetention"), env
            )
            inference_max_tokens = options.get("maxTokens")
            if inference_max_tokens is None and is_anthropic_claude_model(model):
                inference_max_tokens = model["maxTokens"]
            initial_system_message = get_initial_system_message(
                normalized_context["messages"]
            )
            initial_system_prompt = (
                get_system_message_text(initial_system_message)
                if initial_system_message is not None
                else None
            )

            command_input = _build_command_input(
                model,
                normalized_context,
                options,
                cache_retention,
                supports_strict_mode,
                inference_max_tokens,
                initial_system_prompt,
            )
            on_payload = options.get("onPayload")
            if on_payload is not None:
                next_command_input = await _maybe_await(
                    on_payload(command_input, cast("Model[Any]", model))
                )
                if next_command_input is not None:
                    command_input = next_command_input

            retry_options: ProviderRetryOptions = {}
            if (max_retries_value := options.get("maxRetries")) is not None:
                retry_options["maxRetries"] = max_retries_value
            if (max_retry_delay_ms_value := options.get("maxRetryDelayMs")) is not None:
                retry_options["maxRetryDelayMs"] = max_retry_delay_ms_value
            if (signal_value := options.get("signal")) is not None:
                retry_options["signal"] = signal_value

            endpoint = (
                (model.get("baseUrl") or "").rstrip("/")
                if use_explicit_endpoint
                else f"https://bedrock-runtime.{region}.amazonaws.com"
            )
            url = f"{endpoint}/model/{quote(model['id'], safe='')}/converse-stream"
            body_bytes = json.dumps(
                command_input, separators=(",", ":"), ensure_ascii=False
            ).encode()
            headers = await build_request_headers(
                options,
                url,
                body_bytes,
                region,
                skip_auth,
                bearer_token if use_bearer_token else None,
                options_profile,
                env,
            )

            on_response = options.get("onResponse")

            def opened(status: int, response_headers: dict[str, str]) -> None:
                response_request_id["value"] = lookup_header(
                    response_headers, "x-amzn-requestid"
                )
                if on_response is not None:
                    on_response(
                        {"status": status, "headers": response_headers},
                        cast("Model[Any]", model),
                    )

            opened_stream = await open_byte_stream(
                url,
                headers=headers,
                content=body_bytes,
                signal=options.get("signal"),
                timeout_ms=options.get("timeoutMs"),
                on_response=opened,
                retry_options=retry_options,
            )

            async for event in decode_event_stream(
                cast("AsyncIterator[bytes]", opened_stream)
            ):
                on_provider_stream_event = options.get("onProviderStreamEvent")
                if on_provider_stream_event is not None:
                    await _maybe_await(
                        on_provider_stream_event(event, cast("Model[Any]", model))
                    )

                if message_start_value := event.get("messageStart"):
                    if message_start_value.get("role") != "assistant":
                        raise RuntimeError(
                            "Unexpected assistant message start but got user message start instead"
                        )
                    event_stream.push({"type": "start", "partial": cast("Any", output)})
                elif event.get("contentBlockStart") is not None:
                    handle_content_block_start(
                        event["contentBlockStart"], blocks, output, event_stream
                    )
                elif event.get("contentBlockDelta") is not None:
                    handle_content_block_delta(
                        event["contentBlockDelta"], blocks, output, event_stream
                    )
                elif event.get("contentBlockStop") is not None:
                    handle_content_block_stop(
                        event["contentBlockStop"], blocks, output, event_stream
                    )
                elif event.get("messageStop") is not None:
                    raw_stop_reason = event["messageStop"].get("stopReason")
                    output["rawStopReason"] = raw_stop_reason
                    mapped = map_stop_reason(raw_stop_reason)
                    output["stopReason"] = mapped["stopReason"]
                    if error_message_value := mapped.get("errorMessage"):
                        output["errorMessage"] = error_message_value
                elif event.get("metadata") is not None:
                    handle_metadata(event["metadata"], model, output)
                else:
                    for event_name, error_name in STREAM_ERROR_EVENTS.items():
                        if event.get(event_name) is not None:
                            details = event[event_name]
                            message = (
                                details.get("message")
                                if isinstance(details, dict)
                                else None
                            )
                            raise BedrockServiceError(error_name, message or error_name)

            signal = options.get("signal")
            if signal is not None and signal.aborted:
                raise RuntimeError("Request was aborted")
            if output["stopReason"] == "pending":
                raise RuntimeError("Bedrock stream ended without a stop reason")
            if output["stopReason"] in ("error", "aborted"):
                raise RuntimeError(
                    output.get("errorMessage") or "An unknown error occurred"
                )

            # A stream can settle without stopping every block, so finalize here too.
            for block in output["content"]:
                finalize_streaming_block(cast("dict[str, Any]", block))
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
                finalize_streaming_block(cast("dict[str, Any]", block))
            signal = options.get("signal")
            output["stopReason"] = (
                "aborted" if signal is not None and signal.aborted else "error"
            )
            output["errorMessage"] = format_bedrock_error(error)
            if output["stopReason"] == "error":
                append_bedrock_failure_diagnostic(
                    output, error, response_request_id["value"]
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


def _build_command_input(
    model: Model[Literal["bedrock-converse-stream"]],
    context: TranscriptContext,
    options: BedrockOptions,
    cache_retention: CacheRetention,
    supports_strict_mode: bool,
    inference_max_tokens: int | None,
    initial_system_prompt: str | None,
) -> dict[str, Any]:
    """Build the ``ConverseStream`` input, omitting absent optional fields."""
    env = options.get("env")
    inference_config: dict[str, Any] = {}
    if inference_max_tokens is not None:
        inference_config["maxTokens"] = inference_max_tokens
    if (temperature_value := options.get("temperature")) is not None:
        inference_config["temperature"] = temperature_value

    command_input: dict[str, Any] = {
        "modelId": model["id"],
        "messages": convert_messages(context, model, cache_retention, env),
        "inferenceConfig": inference_config,
    }
    system = build_system_prompt(initial_system_prompt, model, cache_retention, env)
    if system is not None:
        command_input["system"] = system
    tool_config = convert_tool_config(
        get_current_tools(context["messages"]),
        options.get("toolChoice"),
        supports_strict_mode,
    )
    if tool_config is not None:
        command_input["toolConfig"] = tool_config
    additional_fields = build_additional_model_request_fields(model, options)
    if additional_fields is not None:
        command_input["additionalModelRequestFields"] = additional_fields
    if (request_metadata_value := options.get("requestMetadata")) is not None:
        command_input["requestMetadata"] = request_metadata_value
    return command_input


def _resolve_region(
    model: Model[Literal["bedrock-converse-stream"]],
    configured_region: str | None,
    endpoint_region: str | None,
    use_explicit_endpoint: bool,
    has_ambient_configured_profile: bool,
    env: ProviderEnv | None,
) -> str:
    """Region resolution: ARN-embedded > explicit option > env vars > profile > default."""
    arn_region_match = re.match(
        r"^arn:aws(?:-[a-z0-9-]+)?:bedrock:([a-z0-9-]+):", model["id"]
    )
    if arn_region_match:
        return arn_region_match.group(1)
    if configured_region:
        return configured_region
    if endpoint_region and use_explicit_endpoint:
        return endpoint_region
    if has_ambient_configured_profile:
        profile = get_provider_env_value("AWS_PROFILE", env) or ""
        return resolve_profile_region(profile, env) or "us-east-1"
    return "us-east-1"


async def build_request_headers(
    options: BedrockOptions,
    url: str,
    body: bytes,
    region: str,
    skip_auth: bool,
    bearer_token: str | None,
    profile: str | None,
    env: ProviderEnv | None,
) -> dict[str, str]:
    """Custom headers merged over the base headers, then signed or bearer-authenticated."""
    headers = _merge_headers(
        {"content-type": "application/json"},
        provider_headers_to_record(options.get("headers")),
    )
    if bearer_token is not None:
        headers["authorization"] = f"Bearer {bearer_token}"
        return headers

    if skip_auth:
        credentials: AwsSigningCredentials | None = {
            "accessKeyId": "dummy-access-key",
            "secretAccessKey": "dummy-secret-key",
        }
    else:
        credentials = cast(
            "AwsSigningCredentials | None",
            await resolve_aws_credentials(profile, env, region, options.get("signal")),
        )
    if credentials is None:
        raise RuntimeError(
            "Unable to resolve AWS credentials for Bedrock. Set AWS_ACCESS_KEY_ID/"
            "AWS_SECRET_ACCESS_KEY, configure a profile, or set AWS_BEARER_TOKEN_BEDROCK."
        )

    headers["x-amz-content-sha256"] = hashlib.sha256(body).hexdigest()
    return sign_aws_request(
        method="POST",
        url=url,
        headers=headers,
        payload=body,
        region=region,
        service="bedrock",
        credentials=credentials,
    )


def _merge_headers(
    base: dict[str, str], custom: dict[str, str] | None
) -> dict[str, str]:
    """Merge caller headers case-insensitively; reserved SigV4 headers are skipped."""
    merged = dict(base)
    by_lower_name = {name.lower(): name for name in merged}
    for name, value in (custom or {}).items():
        if is_reserved_header(name):
            continue
        existing = by_lower_name.get(name.lower())
        if existing is not None:
            merged.pop(existing)
        merged[name] = value
        by_lower_name[name.lower()] = name
    return merged


RESERVED_HEADER_EXACT = {"authorization", "host"}


def is_reserved_header(name: str) -> bool:
    lowered = name.lower()
    return lowered.startswith("x-amz-") or lowered in RESERVED_HEADER_EXACT


async def _maybe_await(value: Any) -> Any:
    if hasattr(value, "__await__"):
        return await value
    return value


def _create_output(
    model: Model[Literal["bedrock-converse-stream"]],
) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": [],
        "api": "bedrock-converse-stream",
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


def format_bedrock_error(error: BaseException) -> str:
    """Format a Bedrock error with a human-readable prefix."""
    normalized = normalize_provider_error(error)
    status_value = normalized.get("status")
    body_value = normalized.get("body")
    has_separate_body = (
        not normalized["messageCarriesBody"]
        and status_value is not None
        and body_value is not None
    )
    core = (
        f"{status_value}: {body_value}" if has_separate_body else normalized["message"]
    )
    data_retention_hint = (
        f" See {BEDROCK_DATA_RETENTION_DOCS_URL} for supported data retention modes."
        if re.search(r"data retention mode", core, re.IGNORECASE)
        else ""
    )
    error_name = extract_bedrock_error_code(error)
    if error_name is not None:
        prefix = BEDROCK_ERROR_PREFIXES.get(error_name, error_name)
        return f"{prefix}: {core}{data_retention_hint}"
    return f"{core}{data_retention_hint}"


def normalize_diagnostic_value(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if len(trimmed) == 0 or len(trimmed) > MAX_BEDROCK_DIAGNOSTIC_VALUE_CHARS:
        return None
    return trimmed


def extract_bedrock_error_code(error: BaseException) -> str | None:
    """The SDK puts the modeled code on ``error.name``; Bedrock codes end in ``Exception``."""
    name = getattr(error, "name", None)
    if not (isinstance(name, str) and name.endswith("Exception")):
        # HTTP-level errors carry the modeled name in the AWS header instead.
        header_name = lookup_header(getattr(error, "headers", None), "x-amzn-errortype")
        if not header_name:
            return None
        name = header_name.split(":", 1)[0]
        if not name.endswith("Exception"):
            return None
    return normalize_diagnostic_value(name)


def append_bedrock_failure_diagnostic(
    output: dict[str, Any],
    error: BaseException,
    fallback_request_id: str | None,
) -> None:
    details: dict[str, Any] = {}
    status = getattr(error, "status", None)
    if isinstance(status, int):
        details["status"] = status
    error_code = extract_bedrock_error_code(error)
    if error_code is not None:
        details["errorCode"] = error_code
    request_id = (
        normalize_diagnostic_value(getattr(error, "requestId", None))
        or normalize_diagnostic_value(
            lookup_header(getattr(error, "headers", None), "x-amzn-requestid")
        )
        or fallback_request_id
    )
    if request_id is not None:
        details["requestId"] = request_id
    if not details:
        return
    append_assistant_message_diagnostic(
        cast("Any", output),
        {
            "type": "bedrock_response_failure",
            "timestamp": int(time.time() * 1000),
            "details": details,
        },
    )


def stream_simple(
    model: Model[Literal["bedrock-converse-stream"]],
    context: TranscriptContext,
    options: SimpleStreamOptions | None = None,
) -> AssistantMessageEventStream:
    options = options or {}
    base = cast(
        "BedrockOptions",
        {
            **build_base_options(model, context, options),
            "toolChoice": options.get("toolChoice"),
        },
    )
    reasoning = options.get("reasoning")
    if not reasoning:
        return stream(model, context, base)

    if is_anthropic_claude_model(model):
        if supports_adaptive_thinking(model["id"], model.get("name")):
            base["reasoning"] = reasoning
            if (thinking_budgets_value := options.get("thinkingBudgets")) is not None:
                base["thinkingBudgets"] = thinking_budgets_value
            return stream(model, context, base)

        # Undefined means the caller did not request an output cap; let the helper use
        # the model cap, or the thinking budget would become the entire maxTokens value.
        adjusted = adjust_max_tokens_for_thinking(
            base.get("maxTokens"),
            model["maxTokens"],
            reasoning,
            options.get("thinkingBudgets"),
        )
        max_tokens = clamp_max_tokens_to_context(model, context, adjusted["maxTokens"])
        thinking_budgets = dict(options.get("thinkingBudgets") or {})
        thinking_budgets[clamp_reasoning(reasoning)] = min(
            adjusted["thinkingBudget"], max(0, max_tokens - 1024)
        )
        base["maxTokens"] = max_tokens
        base["reasoning"] = reasoning
        base["thinkingBudgets"] = cast("ThinkingBudgets", thinking_budgets)
        return stream(model, context, base)

    base["reasoning"] = reasoning
    if (thinking_budgets_value := options.get("thinkingBudgets")) is not None:
        base["thinkingBudgets"] = thinking_budgets_value
    return stream(model, context, base)


def handle_content_block_start(
    event: dict[str, Any],
    blocks: list[dict[str, Any]],
    output: dict[str, Any],
    stream: AssistantMessageEventStream,
) -> None:
    index = event.get("contentBlockIndex")
    start = event.get("start") or {}
    tool_use = start.get("toolUse")
    if tool_use is not None:
        block: dict[str, Any] = {
            "type": "toolCall",
            "id": tool_use.get("toolUseId") or "",
            "name": tool_use.get("name") or "",
            "arguments": {},
            "partialJson": "",
            "index": index,
        }
        output["content"].append(block)
        stream.push(
            cast(
                "AssistantMessageEvent",
                {
                    "type": "toolcall_start",
                    "contentIndex": len(blocks) - 1,
                    "partial": cast("Any", output),
                },
            )
        )


def handle_content_block_delta(
    event: dict[str, Any],
    blocks: list[dict[str, Any]],
    output: dict[str, Any],
    stream: AssistantMessageEventStream,
) -> None:
    content_block_index = event.get("contentBlockIndex")
    delta = event.get("delta") or {}
    index = next(
        (
            i
            for i, block in enumerate(blocks)
            if block.get("index") == content_block_index
        ),
        -1,
    )
    block = blocks[index] if index >= 0 else None

    if delta.get("text") is not None:
        # No contentBlockStart is sent for text blocks, so create on first delta.
        if block is None:
            block = {"type": "text", "text": "", "index": content_block_index}
            output["content"].append(block)
            index = len(blocks) - 1
            stream.push(
                {
                    "type": "text_start",
                    "contentIndex": index,
                    "partial": cast("Any", output),
                }
            )
        if block["type"] == "text":
            block["text"] += delta["text"]
            stream.push(
                {
                    "type": "text_delta",
                    "contentIndex": index,
                    "delta": delta["text"],
                    "partial": cast("Any", output),
                }
            )
    elif (
        delta.get("toolUse") is not None
        and block is not None
        and block["type"] == "toolCall"
    ):
        tool_input = delta["toolUse"].get("input") or ""
        block["partialJson"] = (block.get("partialJson") or "") + tool_input
        block["arguments"] = parse_streaming_json(block["partialJson"])
        stream.push(
            cast(
                "AssistantMessageEvent",
                {
                    "type": "toolcall_delta",
                    "contentIndex": index,
                    "delta": tool_input,
                    "partial": cast("Any", output),
                },
            )
        )
    elif delta.get("reasoningContent") is not None:
        reasoning = delta["reasoningContent"]
        thinking_block = block
        thinking_index = index
        if thinking_block is None:
            thinking_block = {
                "type": "thinking",
                "thinking": "",
                "thinkingSignature": "",
                "index": content_block_index,
            }
            output["content"].append(thinking_block)
            thinking_index = len(blocks) - 1
            stream.push(
                {
                    "type": "thinking_start",
                    "contentIndex": thinking_index,
                    "partial": cast("Any", output),
                }
            )
        if thinking_block["type"] == "thinking":
            if text_value := reasoning.get("text"):
                thinking_block["thinking"] += text_value
                stream.push(
                    {
                        "type": "thinking_delta",
                        "contentIndex": thinking_index,
                        "delta": reasoning["text"],
                        "partial": cast("Any", output),
                    }
                )
            # ``thinkingSignature`` holds either an Anthropic signature or an opaque
            # redacted payload, never both.
            if reasoning.get("signature") and not thinking_block.get("redacted"):
                thinking_block["thinkingSignature"] = (
                    thinking_block.get("thinkingSignature") or ""
                ) + reasoning["signature"]
            redacted_content = reasoning.get("redactedContent")
            if redacted_content:
                # Encrypted reasoning from non-Anthropic models on Bedrock. The payload
                # is opaque, so keep it verbatim in ``thinkingSignature``.
                if not thinking_block.get("redacted"):
                    thinking_block["redacted"] = True
                    thinking_block["thinkingSignature"] = ""
                    thinking_block["thinking"] += REDACTED_THINKING_PLACEHOLDER
                    stream.push(
                        {
                            "type": "thinking_delta",
                            "contentIndex": thinking_index,
                            "delta": REDACTED_THINKING_PLACEHOLDER,
                            "partial": cast("Any", output),
                        }
                    )
                chunks = thinking_block.setdefault("redactedChunks", [])
                chunks.append(base64.b64decode(redacted_content))


def flush_redacted_content(block: dict[str, Any]) -> None:
    """Encode buffered encrypted reasoning into ``thinkingSignature``."""
    if block.get("type") != "thinking" or "redactedChunks" not in block:
        return
    block["thinkingSignature"] = base64.b64encode(
        b"".join(block["redactedChunks"])
    ).decode()
    del block["redactedChunks"]


def finalize_streaming_block(block: dict[str, Any]) -> None:
    """Strip every streaming scratch field."""
    block.pop("index", None)
    block.pop("partialJson", None)
    flush_redacted_content(block)


def handle_metadata(
    event: dict[str, Any],
    model: Model[Literal["bedrock-converse-stream"]],
    output: dict[str, Any],
) -> None:
    usage = event.get("usage")
    if usage is None:
        return
    output_usage = output["usage"]
    output_usage["input"] = usage.get("inputTokens") or 0
    output_usage["output"] = usage.get("outputTokens") or 0
    output_usage["cacheRead"] = usage.get("cacheReadInputTokens") or 0
    output_usage["cacheWrite"] = usage.get("cacheWriteInputTokens") or 0
    output_usage["cacheWrite1h"] = sum(
        detail.get("inputTokens") or 0
        for detail in usage.get("cacheDetails") or []
        if detail.get("ttl") == "1h"
    )
    output_usage["totalTokens"] = usage.get("totalTokens") or (
        output_usage["input"] + output_usage["output"]
    )
    calculate_cost(cast("Any", model), cast("Any", output_usage))


def handle_content_block_stop(
    event: dict[str, Any],
    blocks: list[dict[str, Any]],
    output: dict[str, Any],
    stream: AssistantMessageEventStream,
) -> None:
    index = next(
        (
            i
            for i, block in enumerate(blocks)
            if block.get("index") == event.get("contentBlockIndex")
        ),
        -1,
    )
    if index < 0:
        return
    block = blocks[index]
    block.pop("index", None)

    block_type = block["type"]
    if block_type == "text":
        stream.push(
            {
                "type": "text_end",
                "contentIndex": index,
                "content": block["text"],
                "partial": cast("Any", output),
            }
        )
    elif block_type == "thinking":
        flush_redacted_content(block)
        stream.push(
            {
                "type": "thinking_end",
                "contentIndex": index,
                "content": block["thinking"],
                "partial": cast("Any", output),
            }
        )
    elif block_type == "toolCall":
        block["arguments"] = parse_streaming_json(block.get("partialJson"))
        block.pop("partialJson", None)
        stream.push(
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


def get_model_match_candidates(
    model_id: str, model_name: str | None = None
) -> list[str]:
    """Model id and display name, each raw and punctuation-normalized."""
    values = [model_id, model_name] if model_name else [model_id]
    candidates: list[str] = []
    for value in values:
        lowered = value.lower()
        candidates.append(lowered)
        candidates.append(re.sub(r"[\s_.:]+", "-", lowered))
    return candidates


def supports_adaptive_thinking(model_id: str, model_name: str | None = None) -> bool:
    return any(
        "opus-4-6" in candidate
        or "opus-4-7" in candidate
        or "opus-4-8" in candidate
        or "opus-5" in candidate
        or "sonnet-4-6" in candidate
        or "sonnet-5" in candidate
        or "fable-5" in candidate
        for candidate in get_model_match_candidates(model_id, model_name)
    )


def supports_native_xhigh_effort(
    model: Model[Literal["bedrock-converse-stream"]],
) -> bool:
    return any(
        "opus-4-7" in candidate
        or "opus-4-8" in candidate
        or "opus-5" in candidate
        or "sonnet-5" in candidate
        or "fable-5" in candidate
        for candidate in get_model_match_candidates(model["id"], model.get("name"))
    )


def supports_thinking_block_binding(
    model: Model[Literal["bedrock-converse-stream"]],
) -> bool:
    return any(
        "opus-4-7" in candidate
        or "opus-4-8" in candidate
        or "opus-5" in candidate
        or "sonnet-5" in candidate
        or "fable-5" in candidate
        for candidate in get_model_match_candidates(model["id"], model.get("name"))
    )


def map_thinking_level_to_effort(
    model: Model[Literal["bedrock-converse-stream"]],
    level: ThinkingLevel | None,
) -> BedrockEffort:
    if level == "xhigh" and supports_native_xhigh_effort(model):
        return "xhigh"

    mapped = (model.get("thinkingLevelMap") or {}).get(level) if level else None
    if isinstance(mapped, str):
        return cast("BedrockEffort", mapped)

    if level in ("minimal", "low"):
        return "low"
    if level == "medium":
        return "medium"
    return "high"


def resolve_cache_retention(
    cache_retention: CacheRetention | None, env: ProviderEnv | None
) -> CacheRetention:
    """Defaults to "short"; ``SEED_CACHE_RETENTION`` is kept for backward compatibility."""
    if cache_retention:
        return cache_retention
    if get_provider_env_value("SEED_CACHE_RETENTION", env) == "long":
        return "long"
    return "short"


def is_anthropic_claude_model(model: Model[Any]) -> bool:
    """A Claude model on Bedrock; ids and names cover inference-profile ARNs."""
    id = (model.get("id") or "").lower()
    name = (model.get("name") or "").lower()
    return (
        "anthropic.claude" in id
        or "anthropic/claude" in id
        or "anthropic.claude" in name
        or "anthropic/claude" in name
        or "claude" in name
    )


def supports_prompt_caching(model: Model[Any], env: ProviderEnv | None = None) -> bool:
    """Whether the model accepts explicit cache points."""
    candidates = get_model_match_candidates(model["id"], model.get("name"))
    if not any("claude" in candidate for candidate in candidates):
        # Application inference profiles don't contain the model name in the ARN.
        return get_provider_env_value("AWS_BEDROCK_FORCE_CACHE", env) == "1"
    if any(
        "fable-5" in candidate or "opus-5" in candidate or "sonnet-5" in candidate
        for candidate in candidates
    ):
        return True
    if any("-4-" in candidate for candidate in candidates):
        return True
    if any("claude-3-7-sonnet" in candidate for candidate in candidates):
        return True
    return any("claude-3-5-haiku" in candidate for candidate in candidates)


def supports_thinking_signature(model: Model[Any]) -> bool:
    return is_anthropic_claude_model(model)


def build_system_prompt(
    system_prompt: str | None,
    model: Model[Any],
    cache_retention: CacheRetention,
    env: ProviderEnv | None = None,
) -> list[dict[str, Any]] | None:
    if not system_prompt:
        return None
    blocks: list[dict[str, Any]] = [{"text": sanitize_surrogates(system_prompt)}]
    if cache_retention != "none" and supports_prompt_caching(model, env):
        cache_point: dict[str, Any] = {"type": "default"}
        if cache_retention == "long":
            cache_point["ttl"] = "1h"
        blocks.append({"cachePoint": cache_point})
    return blocks


def normalize_tool_call_id(id: str) -> str:
    sanitized = re.sub(r"[^a-zA-Z0-9_-]", "_", id)
    return sanitized[:64] if len(sanitized) > 64 else sanitized


def create_non_blank_text_block(text: str) -> dict[str, Any] | None:
    sanitized = sanitize_surrogates(text)
    return {"text": sanitized} if sanitized.strip() else None


def create_required_text_block(text: str) -> dict[str, Any]:
    return create_non_blank_text_block(text) or {"text": EMPTY_TEXT_PLACEHOLDER}


def sanitize_bedrock_document(value: Any) -> Any:
    if isinstance(value, list):
        return [sanitize_bedrock_document(item) for item in value]
    if isinstance(value, dict):
        return {
            key: sanitize_bedrock_document(nested)
            for key, nested in value.items()
            if len(key) > 0
        }
    return value


def convert_tool_result_content(content: list[Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for block in content:
        if block["type"] == "image":
            result.append(
                {"image": create_image_block(block["mimeType"], block["data"])}
            )
        else:
            text_block = create_non_blank_text_block(block["text"])
            if text_block is not None:
                result.append(text_block)
    if not result:
        result.append({"text": EMPTY_TEXT_PLACEHOLDER})
    return result


def convert_messages(
    context: TranscriptContext,
    model: Model[Any],
    cache_retention: CacheRetention,
    env: ProviderEnv | None = None,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    transformed_messages = transform_messages(
        without_initial_system_message(context["messages"]),
        model,
        lambda id, _model, _message: normalize_tool_call_id(id),
    )

    index = 0
    while index < len(transformed_messages):
        message = transformed_messages[index]

        if message["role"] == "user":
            content: list[dict[str, Any]] = []
            if isinstance(message["content"], str):
                content.append(create_required_text_block(message["content"]))
            else:
                for block in message["content"]:
                    if block["type"] == "text":
                        text_block = create_non_blank_text_block(block["text"])
                        if text_block is not None:
                            content.append(text_block)
                    elif block["type"] == "image":
                        content.append(
                            {
                                "image": create_image_block(
                                    block["mimeType"], block["data"]
                                )
                            }
                        )
                if not content:
                    content.append({"text": EMPTY_TEXT_PLACEHOLDER})
            result.append({"role": "user", "content": content})

        elif message["role"] == "assistant":
            # Bedrock rejects messages with empty content arrays (e.g. from aborted requests).
            if message["content"]:
                content_blocks: list[dict[str, Any]] = []
                for assistant_block in message["content"]:
                    if assistant_block["type"] == "text":
                        text_block = create_non_blank_text_block(
                            assistant_block["text"]
                        )
                        if text_block is not None:
                            content_blocks.append(text_block)
                    elif assistant_block["type"] == "toolCall":
                        content_blocks.append(
                            {
                                "toolUse": {
                                    "toolUseId": assistant_block["id"],
                                    "name": assistant_block["name"],
                                    "input": sanitize_bedrock_document(
                                        assistant_block["arguments"]
                                    ),
                                }
                            }
                        )
                    elif assistant_block["type"] == "thinking":
                        # Encrypted reasoning is opaque: replay the stored payload as the
                        # ``redactedContent`` member instead of lowering it to reasoning text.
                        if assistant_block.get("redacted"):
                            redacted_content = decode_redacted_content(
                                assistant_block.get("thinkingSignature")
                            )
                            if redacted_content:
                                content_blocks.append(
                                    {
                                        "reasoningContent": {
                                            "redactedContent": redacted_content
                                        }
                                    }
                                )
                            continue
                        thinking = sanitize_surrogates(assistant_block["thinking"])
                        if not thinking.strip():
                            continue
                        if supports_thinking_signature(model):
                            # Signatures arrive after thinking deltas. A assistantBlock without one
                            # can't be replayed as reasoning, so fall back to plain text.
                            signature = assistant_block.get("thinkingSignature") or ""
                            if not signature.strip():
                                content_blocks.append({"text": thinking})
                            else:
                                content_blocks.append(
                                    {
                                        "reasoningContent": {
                                            "reasoningText": {
                                                "text": thinking,
                                                "signature": signature,
                                            }
                                        }
                                    }
                                )
                        else:
                            content_blocks.append(
                                {
                                    "reasoningContent": {
                                        "reasoningText": {"text": thinking}
                                    }
                                }
                            )
                if content_blocks:
                    result.append({"role": "assistant", "content": content_blocks})

        elif message["role"] == "toolResult":
            # Bedrock requires all tool results of one turn in a single user message.
            tool_results: list[dict[str, Any]] = [
                {
                    "toolResult": {
                        "toolUseId": message["toolCallId"],
                        "content": convert_tool_result_content(message["content"]),
                        "status": "error" if message.get("isError") else "success",
                    }
                }
            ]
            next_index = index + 1
            while (
                next_index < len(transformed_messages)
                and transformed_messages[next_index]["role"] == "toolResult"
            ):
                next_message = transformed_messages[next_index]
                assert next_message["role"] == "toolResult"
                tool_results.append(
                    {
                        "toolResult": {
                            "toolUseId": next_message["toolCallId"],
                            "content": convert_tool_result_content(
                                next_message["content"]
                            ),
                            "status": "error"
                            if next_message.get("isError")
                            else "success",
                        }
                    }
                )
                next_index += 1
            index = next_index - 1
            result.append({"role": "user", "content": tool_results})

        index += 1

    # Cache point on the last user message for supported Claude models.
    if cache_retention != "none" and supports_prompt_caching(model, env) and result:
        last_message = result[-1]
        if last_message["role"] == "user":
            cache_point: dict[str, Any] = {"type": "default"}
            if cache_retention == "long":
                cache_point["ttl"] = "1h"
            last_message["content"].append({"cachePoint": cache_point})

    return result


def convert_tool_config(
    tools: list[Tool] | None,
    tool_choice: BedrockToolChoice | None,
    supports_strict_mode: bool,
) -> dict[str, Any] | None:
    if not tools:
        return None
    if tool_choice == "none":
        return None

    bedrock_tools: list[dict[str, Any]] = []
    for tool in tools:
        strict = resolve_json_schema_strict_sampling(tool, supports_strict_mode)
        tool_spec: dict[str, Any] = {
            "name": tool["name"],
            "description": tool["description"],
            "inputSchema": {"json": get_json_schema_tool_parameters(tool, strict)},
        }
        if strict is True:
            tool_spec["strict"] = True
        bedrock_tools.append({"toolSpec": tool_spec})

    bedrock_tool_choice: dict[str, Any] | None = None
    if tool_choice == "auto":
        bedrock_tool_choice = {"auto": {}}
    elif tool_choice == "any":
        bedrock_tool_choice = {"any": {}}
    elif isinstance(tool_choice, dict) and tool_choice.get("type") == "tool":
        bedrock_tool_choice = {"tool": {"name": tool_choice["name"]}}

    tool_config: dict[str, Any] = {"tools": bedrock_tools}
    if bedrock_tool_choice is not None:
        tool_config["toolChoice"] = bedrock_tool_choice
    return tool_config


def map_stop_reason(reason: str | None) -> dict[str, Any]:
    if reason in ("end_turn", "stop_sequence"):
        return {"stopReason": "stop"}
    if reason in ("max_tokens", "model_context_window_exceeded"):
        return {"stopReason": "length"}
    if reason == "tool_use":
        return {"stopReason": "toolUse"}
    if reason:
        return {
            "stopReason": "error",
            "errorMessage": f"Provider stopped with: {reason}",
        }
    return {"stopReason": "error"}


def get_configured_bedrock_region(options: BedrockOptions) -> str | None:
    return (
        options.get("region")
        or get_provider_env_value("AWS_REGION", options.get("env"))
        or get_provider_env_value("AWS_DEFAULT_REGION", options.get("env"))
        or None
    )


def get_standard_bedrock_endpoint_region(base_url: str | None) -> str | None:
    if not base_url:
        return None
    try:
        hostname = urlsplit(base_url).hostname or ""
    except ValueError:
        return None
    match = re.fullmatch(
        r"bedrock-runtime(?:-fips)?\.([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?",
        hostname.lower(),
    )
    return match.group(1) if match else None


def should_use_explicit_bedrock_endpoint(
    base_url: str,
    configured_region: str | None,
    has_ambient_configured_profile: bool,
) -> bool:
    if get_standard_bedrock_endpoint_region(base_url) is None:
        return True
    return not configured_region and not has_ambient_configured_profile


def is_gov_cloud_bedrock_target(model: Model[Any], options: BedrockOptions) -> bool:
    region = get_configured_bedrock_region(options)
    if region is not None and region.lower().startswith("us-gov-"):
        return True
    model_id = model["id"].lower()
    return model_id.startswith(("us-gov.", "arn:aws-us-gov:"))


DEFAULT_REASONING_BUDGETS: dict[str, int] = {
    "minimal": 1024,
    "low": 2048,
    "medium": 8192,
    "high": 16384,
    "xhigh": 16384,
    "max": 16384,
}


def build_additional_model_request_fields(
    model: Model[Any], options: BedrockOptions
) -> dict[str, Any] | None:
    reasoning = options.get("reasoning")
    if not reasoning or not model.get("reasoning"):
        return None
    if not is_anthropic_claude_model(model):
        return None

    # GovCloud Bedrock currently rejects the Claude thinking.display field.
    is_gov_cloud = is_gov_cloud_bedrock_target(model, options)
    display = None if is_gov_cloud else (options.get("thinkingDisplay") or "summarized")
    # Replayed signed thinking blocks are bound to the system prompt and tools they
    # were created with; drop stale blocks instead of failing the replay.
    use_block_binding = not is_gov_cloud and supports_thinking_block_binding(model)
    adaptive = supports_adaptive_thinking(model["id"], model.get("name"))

    if adaptive:
        thinking: dict[str, Any] = {"type": "adaptive"}
        if display is not None:
            thinking["display"] = display
        if use_block_binding:
            thinking["block_binding"] = {"prefix_mismatch_behavior": "drop_block"}
        result: dict[str, Any] = {
            "thinking": thinking,
            "output_config": {"effort": map_thinking_level_to_effort(model, reasoning)},
        }
        if use_block_binding:
            result["anthropic_beta"] = [THINKING_BINDING_CONTROLS_BETA]
    else:
        # Custom budgets only cover token-based levels through high.
        level = "high" if reasoning in ("xhigh", "max") else reasoning
        budget = (options.get("thinkingBudgets") or {}).get(level) or (
            DEFAULT_REASONING_BUDGETS[reasoning]
        )
        enabled_thinking: dict[str, Any] = {
            "type": "enabled",
            "budget_tokens": budget,
        }
        if display is not None:
            enabled_thinking["display"] = display
        result = {"thinking": enabled_thinking}

    interleaved_thinking = options.get("interleavedThinking")
    if interleaved_thinking is None:
        interleaved_thinking = True
    if not adaptive and interleaved_thinking:
        result["anthropic_beta"] = ["interleaved-thinking-2025-05-14"]

    return result


def create_image_block(mime_type: str, data: str) -> dict[str, Any]:
    format = {
        "image/jpeg": "jpeg",
        "image/jpg": "jpeg",
        "image/png": "png",
        "image/gif": "gif",
        "image/webp": "webp",
    }.get(mime_type)
    if format is None:
        raise RuntimeError(f"Unknown image type: {mime_type}")
    return {"source": {"bytes": data}, "format": format}


def decode_redacted_content(signature: str | None) -> str | None:
    """A stored redacted payload is base64 on the wire; drop unparseable ones."""
    if not signature:
        return None
    try:
        base64.b64decode(signature, validate=True)
    except ValueError:
        return None
    return signature


__all__ = [
    "BEDROCK_ERROR_PREFIXES",
    "BedrockOptions",
    "BedrockServiceError",
    "BedrockThinkingDisplay",
    "build_additional_model_request_fields",
    "build_request_headers",
    "build_system_prompt",
    "convert_messages",
    "convert_tool_config",
    "create_image_block",
    "format_bedrock_error",
    "get_model_match_candidates",
    "get_standard_bedrock_endpoint_region",
    "is_anthropic_claude_model",
    "map_stop_reason",
    "map_thinking_level_to_effort",
    "normalize_tool_call_id",
    "resolve_cache_retention",
    "should_use_explicit_bedrock_endpoint",
    "stream",
    "stream_simple",
    "supports_adaptive_thinking",
    "supports_prompt_caching",
    "supports_thinking_signature",
]

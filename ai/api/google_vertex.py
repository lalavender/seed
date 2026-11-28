"""Google Vertex AI adapter. Builds the Vertex REST request over ``httpx`` SSE and
authenticates with either a Vertex API key (Express mode) or Application
Default Credentials.
"""

import asyncio
import json
import re
import time
from typing import Any, Literal, TypedDict, cast
from urllib.parse import urlsplit

from ..model.models_cost import calculate_cost
from ..model.models_thinking import clamp_thinking_level
from ..types import (
    AssistantMessageEvent,
    Model,
    ProviderEnv,
    ProviderHeaders,
    SimpleStreamOptions,
    StreamOptions,
    ThinkingBudgets,
    ToolCall,
    TranscriptContext,
    Usage,
)
from ..utils.error_body import format_provider_error, normalize_provider_error
from ..utils.event_stream import AssistantMessageEventStream
from ..utils.google_auth import get_google_access_token
from ..utils.headers import provider_headers_to_record
from ..utils.identity import ClientIdentity, get_identity_headers
from ..utils.provider_env import get_provider_env_value
from ..utils.provider_retry import ProviderRetryOptions
from ..utils.sanitize_unicode import sanitize_surrogates
from ..utils.text import get_system_message_text
from ..utils.transcript import (
    collapse_system_messages,
    get_current_tools,
    get_initial_system_message,
)
from .core.simple_options import build_base_options
from .core.transport import open_sse_stream
from .google_shared import (
    GoogleApiThinkingLevel,
    ResolvedGoogleThinkingLevel,
    convert_messages,
    convert_tools,
    get_disabled_google_thinking_config,
    is_thinking_part,
    map_stop_reason,
    resolve_google_function_calling_mode,
    resolve_google_thinking_level,
    retain_thought_signature,
    supports_google_strict_tool_sampling,
    to_google_sdk_thinking_level,
    to_google_thinking_level,
    uses_google_thinking_level,
)

API_VERSION = "v1"
GCP_VERTEX_CREDENTIALS_MARKER = "gcp-vertex-credentials"
#: Express-mode endpoint, also used for the ``global`` location.
DEFAULT_BASE_URL = "https://aiplatform.googleapis.com"
#: Locations that use the multi-regional ``rep`` endpoint.
MULTI_REGIONAL_LOCATIONS = ("us", "eu")

# Counter for generating unique tool call IDs.
tool_call_counter = 0


class GoogleVertexThinkingOptions(TypedDict, total=False):
    enabled: bool
    # -1 for dynamic, 0 to disable.
    budgetTokens: int
    level: GoogleApiThinkingLevel


class GoogleVertexOptions(StreamOptions, total=False):
    toolChoice: Literal["auto", "none", "any"]
    thinking: GoogleVertexThinkingOptions
    project: str
    location: str


class GoogleVertexClient(TypedDict):
    """Resolved endpoint and headers for one request."""

    baseUrl: str
    # Empty when the custom base URL already carries the version segment.
    apiVersion: str
    # ``projects/<project>/locations/<location>``; empty for Express mode and for
    # a custom base URL, which is treated as the collection root.
    projectPath: str
    headers: dict[str, str]


def _build_headers(
    model: Model[Literal["google-vertex"]],
    options_headers: ProviderHeaders | None,
    identity: ClientIdentity | None,
) -> dict[str, str]:
    headers = provider_headers_to_record(
        get_identity_headers(model, identity), model.get("headers"), options_headers
    )
    return dict(headers or {})


def _has_header(headers: dict[str, str], name: str) -> bool:
    lowered = name.lower()
    return any(key.lower() == lowered for key in headers)


async def create_client(
    model: Model[Literal["google-vertex"]],
    project: str,
    location: str,
    options_headers: ProviderHeaders | None = None,
    env: ProviderEnv | None = None,
    identity: ClientIdentity | None = None,
) -> GoogleVertexClient:
    """Vertex client authenticated with Application Default Credentials."""
    access_token = await get_google_access_token(env)
    base_url, api_version, project_path = _resolve_endpoint(model, project, location)
    headers = _build_headers(model, options_headers, identity)
    # The SDK only adds auth headers that the caller did not set.
    if not _has_header(headers, "authorization"):
        headers["Authorization"] = f"Bearer {access_token}"
    return GoogleVertexClient(
        baseUrl=base_url,
        apiVersion=api_version,
        projectPath=project_path,
        headers=headers,
    )


def create_client_with_api_key(
    model: Model[Literal["google-vertex"]],
    api_key: str,
    options_headers: ProviderHeaders | None = None,
    identity: ClientIdentity | None = None,
) -> GoogleVertexClient:
    """Vertex client in Express mode, authenticated with an API key."""
    base_url, api_version, project_path = _resolve_endpoint(model, None, None)
    headers = _build_headers(model, options_headers, identity)
    if not _has_header(headers, "x-goog-api-key"):
        headers["x-goog-api-key"] = api_key
    return GoogleVertexClient(
        baseUrl=base_url,
        apiVersion=api_version,
        projectPath=project_path,
        headers=headers,
    )


def _resolve_endpoint(
    model: Model[Literal["google-vertex"]],
    project: str | None,
    location: str | None,
) -> tuple[str, str, str]:
    """``(baseUrl, apiVersion, projectPath)`` for the request, as the SDK builds it."""
    base_url = resolve_custom_base_url(model.get("baseUrl") or "")
    api_version = API_VERSION
    if base_url is not None:
        # ResourceScope.COLLECTION: the base URL is already the collection root, so
        # no project/location segment is prepended.
        if base_url_includes_api_version(base_url):
            api_version = ""
        return base_url.rstrip("/"), api_version, ""

    if project is not None and location is not None:
        return (
            _vertex_base_url_for_location(location),
            api_version,
            f"projects/{project}/locations/{location}",
        )
    return DEFAULT_BASE_URL, api_version, ""


def _vertex_base_url_for_location(location: str) -> str:
    if location == "global":
        return DEFAULT_BASE_URL
    if location in MULTI_REGIONAL_LOCATIONS:
        return f"https://aiplatform.{location}.rep.googleapis.com"
    return f"https://{location}-aiplatform.googleapis.com"


def resolve_custom_base_url(base_url: str) -> str | None:
    trimmed = (base_url or "").strip()
    if not trimmed or "{location}" in trimmed:
        return None
    return trimmed


def base_url_includes_api_version(base_url: str) -> bool:
    try:
        url = urlsplit(base_url)
        return any(
            re.fullmatch(r"v\d+(?:beta\d*)?", part) for part in url.path.split("/")
        )
    except ValueError:
        return re.search(r"(?:^|/)v\d+(?:beta\d*)?(?:/|$)", base_url) is not None


def build_request_url(client: GoogleVertexClient, model_id: str) -> str:
    """The ``streamGenerateContent`` URL for one request."""
    model_path = to_vertex_model_path(model_id)
    segments = [client["baseUrl"]]
    if client["apiVersion"]:
        segments.append(client["apiVersion"])
    if client["projectPath"] and not model_path.startswith("projects/"):
        segments.append(client["projectPath"])
    segments.append(f"{model_path}:streamGenerateContent?alt=sse")
    return "/".join(segments)


def to_vertex_model_path(model_id: str) -> str:
    """The model resource path the SDK derives from a model id."""
    if not model_id or ".." in model_id or "?" in model_id or "&" in model_id:
        raise RuntimeError("invalid model parameter")
    if model_id.startswith(("publishers/", "projects/", "models/")):
        return model_id
    if "/" in model_id:
        publisher, _, model = model_id.partition("/")
        return f"publishers/{publisher}/models/{model}"
    return f"publishers/google/models/{model_id}"


def resolve_api_key(options: GoogleVertexOptions | None = None) -> str | None:
    api_key = (options or {}).get("apiKey")
    trimmed = api_key.strip() if isinstance(api_key, str) else ""
    if (
        not trimmed
        or trimmed == GCP_VERTEX_CREDENTIALS_MARKER
        or is_placeholder_api_key(trimmed)
    ):
        return None
    return trimmed


def is_placeholder_api_key(api_key: str) -> bool:
    return re.fullmatch(r"<[^>]+>", api_key) is not None


def resolve_project(options: GoogleVertexOptions | None = None) -> str:
    options = options or {}
    project = (
        options.get("project")
        or get_provider_env_value("GOOGLE_CLOUD_PROJECT", options.get("env"))
        or get_provider_env_value("GCLOUD_PROJECT", options.get("env"))
    )
    if not project:
        raise RuntimeError(
            "Vertex AI requires a project ID. Set GOOGLE_CLOUD_PROJECT/GCLOUD_PROJECT "
            "or pass project in options."
        )
    return project


def resolve_location(options: GoogleVertexOptions | None = None) -> str:
    options = options or {}
    location = options.get("location") or get_provider_env_value(
        "GOOGLE_CLOUD_LOCATION", options.get("env")
    )
    if not location:
        raise RuntimeError(
            "Vertex AI requires a location. Set GOOGLE_CLOUD_LOCATION or pass location in options."
        )
    return location


def build_params(
    model: Model[Literal["google-vertex"]],
    context: TranscriptContext,
    options: GoogleVertexOptions | None = None,
) -> dict[str, Any]:
    """Build the ``GenerateContentParameters`` shape (``config`` included)."""
    options = options or {}
    contents = convert_messages(model, context)
    initial_system_message = get_initial_system_message(context["messages"])
    current_tools = get_current_tools(context["messages"])

    generation_config: dict[str, Any] = {}
    if (temperature_value := options.get("temperature")) is not None:
        generation_config["temperature"] = temperature_value
    if (max_tokens_value := options.get("maxTokens")) is not None:
        generation_config["maxOutputTokens"] = max_tokens_value

    supports_strict_mode = supports_google_strict_tool_sampling(model["id"])
    function_calling_mode = (
        resolve_google_function_calling_mode(
            current_tools, options.get("toolChoice"), supports_strict_mode
        )
        if current_tools
        else None
    )
    system_instruction = (
        get_system_message_text(initial_system_message)
        if initial_system_message
        else ""
    )

    config: dict[str, Any] = {}
    config.update(generation_config)
    if system_instruction:
        config["systemInstruction"] = sanitize_surrogates(system_instruction)
    if current_tools:
        config["tools"] = convert_tools(current_tools, False, supports_strict_mode)
    if function_calling_mode is not None:
        config["toolConfig"] = {
            "functionCallingConfig": {"mode": function_calling_mode}
        }

    thinking = options.get("thinking")
    if thinking and thinking.get("enabled") and model.get("reasoning"):
        thinking_config: dict[str, Any] = {"includeThoughts": True}
        thinking_level_value = thinking.get("level")
        thinking_budget_value = thinking.get("budgetTokens")
        if thinking_level_value is not None:
            thinking_config["thinkingLevel"] = to_google_sdk_thinking_level(
                thinking_level_value
            )
        elif thinking_budget_value is not None:
            thinking_config["thinkingBudget"] = thinking_budget_value
        config["thinkingConfig"] = thinking_config
    elif (
        model.get("reasoning") and thinking is not None and not thinking.get("enabled")
    ):
        config["thinkingConfig"] = get_disabled_google_thinking_config(model)

    signal = options.get("signal")
    if signal is not None and signal.aborted:
        raise RuntimeError("Request aborted")

    return {"model": model["id"], "contents": contents, "config": config}


def to_request_body(params: dict[str, Any]) -> dict[str, Any]:
    """Translate ``GenerateContentParameters`` into the REST request body."""
    config: dict[str, Any] = params.get("config") or {}
    body: dict[str, Any] = {"contents": params.get("contents") or []}
    if system_instruction_value := config.get("systemInstruction"):
        body["systemInstruction"] = {"parts": [{"text": system_instruction_value}]}
    if tools_value := config.get("tools"):
        body["tools"] = tools_value
    if (tool_config_value := config.get("toolConfig")) is not None:
        body["toolConfig"] = tool_config_value

    generation_config: dict[str, Any] = {}
    for key in ("temperature", "maxOutputTokens", "topP", "topK", "stopSequences"):
        if config.get(key) is not None:
            generation_config[key] = config[key]
    if (thinking_config_value := config.get("thinkingConfig")) is not None:
        generation_config["thinkingConfig"] = thinking_config_value
    if generation_config:
        body["generationConfig"] = generation_config
    return body


def get_google_budget(
    model: Model[Literal["google-vertex"]],
    level: ResolvedGoogleThinkingLevel,
    custom_budgets: ThinkingBudgets | None = None,
) -> int:
    budget_value = custom_budgets.get(level) if custom_budgets is not None else None
    if budget_value is not None:
        return int(budget_value or 0)

    if "2.5-pro" in model["id"]:
        return {"minimal": 128, "low": 2048, "medium": 8192, "high": 32768}[level]
    if "2.5-flash" in model["id"]:
        return {"minimal": 128, "low": 2048, "medium": 8192, "high": 24576}[level]
    return -1


def _create_output(
    model: Model[Literal["google-vertex"]],
) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": [],
        "api": "google-vertex",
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


async def _maybe_await(value: Any) -> Any:
    if hasattr(value, "__await__"):
        return await value
    return value


def stream(
    model: Model[Literal["google-vertex"]],
    context: TranscriptContext,
    options: GoogleVertexOptions | None = None,
) -> AssistantMessageEventStream:
    """Stream a Vertex AI response."""
    options = options or {}
    event_stream = AssistantMessageEventStream()
    normalized_context = collapse_system_messages(context)
    usage_model = model

    async def run() -> None:
        global tool_call_counter

        output = _create_output(model)
        try:
            api_key = resolve_api_key(options)
            # Either a Vertex API key or ADC with project and location.
            client = (
                create_client_with_api_key(
                    model, api_key, options.get("headers"), options.get("identity")
                )
                if api_key
                else await create_client(
                    model,
                    resolve_project(options),
                    resolve_location(options),
                    options.get("headers"),
                    options.get("env"),
                    options.get("identity"),
                )
            )
            params = build_params(model, normalized_context, options)
            on_payload = options.get("onPayload")
            if on_payload is not None:
                next_params = await _maybe_await(
                    on_payload(params, cast("Model[Any]", model))
                )
                if next_params is not None:
                    params = next_params

            retry_options: ProviderRetryOptions = {}
            if (max_retries_value := options.get("maxRetries")) is not None:
                retry_options["maxRetries"] = max_retries_value
            if (max_retry_delay_ms_value := options.get("maxRetryDelayMs")) is not None:
                retry_options["maxRetryDelayMs"] = max_retry_delay_ms_value
            if (signal_value := options.get("signal")) is not None:
                retry_options["signal"] = signal_value

            url = build_request_url(client, model["id"])
            headers = {**client["headers"], "content-type": "application/json"}
            on_response = options.get("onResponse")

            def opened(status: int, response_headers: dict[str, str]) -> None:
                if on_response is not None:
                    on_response(
                        {"status": status, "headers": response_headers},
                        cast("Model[Any]", model),
                    )

            opened_stream = await open_sse_stream(
                url,
                headers=headers,
                json_body=to_request_body(params),
                signal=options.get("signal"),
                timeout_ms=options.get("timeoutMs"),
                on_response=opened,
                retry_options=retry_options,
            )

            event_stream.push({"type": "start", "partial": cast("Any", output)})
            current_block: dict[str, Any] | None = None
            blocks: list[Any] = output["content"]

            def block_index() -> int:
                return len(blocks) - 1

            async for sse_event in opened_stream:
                data = sse_event.data
                if not data or data.strip() == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                on_provider_stream_event = options.get("onProviderStreamEvent")
                if on_provider_stream_event is not None:
                    await _maybe_await(
                        on_provider_stream_event(chunk, cast("Model[Any]", model))
                    )
                if not isinstance(chunk, dict):
                    continue

                # ``responseId`` is an output-only field identifying each response;
                # keep the first non-empty one from the stream.
                if not output.get("responseId") and chunk.get("responseId"):
                    output["responseId"] = chunk["responseId"]
                candidates = chunk.get("candidates")
                candidate = (
                    candidates[0]
                    if isinstance(candidates, list) and candidates
                    else None
                )
                if isinstance(candidate, dict):
                    content = candidate.get("content")
                    parts = content.get("parts") if isinstance(content, dict) else None
                    for part in parts if isinstance(parts, list) else []:
                        if not isinstance(part, dict):
                            continue
                        if part.get("text") is not None:
                            is_thinking = is_thinking_part(part)
                            if (
                                current_block is None
                                or (is_thinking and current_block["type"] != "thinking")
                                or (not is_thinking and current_block["type"] != "text")
                            ):
                                if current_block is not None:
                                    if current_block["type"] == "text":
                                        event_stream.push(
                                            {
                                                "type": "text_end",
                                                "contentIndex": len(blocks) - 1,
                                                "content": current_block["text"],
                                                "partial": cast("Any", output),
                                            }
                                        )
                                    else:
                                        event_stream.push(
                                            {
                                                "type": "thinking_end",
                                                "contentIndex": block_index(),
                                                "content": current_block["thinking"],
                                                "partial": cast("Any", output),
                                            }
                                        )
                                if is_thinking:
                                    current_block = {"type": "thinking", "thinking": ""}
                                    blocks.append(current_block)
                                    event_stream.push(
                                        {
                                            "type": "thinking_start",
                                            "contentIndex": block_index(),
                                            "partial": cast("Any", output),
                                        }
                                    )
                                else:
                                    current_block = {"type": "text", "text": ""}
                                    blocks.append(current_block)
                                    event_stream.push(
                                        {
                                            "type": "text_start",
                                            "contentIndex": block_index(),
                                            "partial": cast("Any", output),
                                        }
                                    )
                            if current_block["type"] == "thinking":
                                current_block["thinking"] += part["text"]
                                signature = retain_thought_signature(
                                    current_block.get("thinkingSignature"),
                                    part.get("thoughtSignature"),
                                )
                                if signature is not None:
                                    current_block["thinkingSignature"] = signature
                                event_stream.push(
                                    {
                                        "type": "thinking_delta",
                                        "contentIndex": block_index(),
                                        "delta": part["text"],
                                        "partial": cast("Any", output),
                                    }
                                )
                            else:
                                current_block["text"] += part["text"]
                                signature = retain_thought_signature(
                                    current_block.get("textSignature"),
                                    part.get("thoughtSignature"),
                                )
                                if signature is not None:
                                    current_block["textSignature"] = signature
                                event_stream.push(
                                    {
                                        "type": "text_delta",
                                        "contentIndex": block_index(),
                                        "delta": part["text"],
                                        "partial": cast("Any", output),
                                    }
                                )

                        function_call = part.get("functionCall")
                        if isinstance(function_call, dict):
                            if current_block is not None:
                                if current_block["type"] == "text":
                                    event_stream.push(
                                        {
                                            "type": "text_end",
                                            "contentIndex": block_index(),
                                            "content": current_block["text"],
                                            "partial": cast("Any", output),
                                        }
                                    )
                                else:
                                    event_stream.push(
                                        {
                                            "type": "thinking_end",
                                            "contentIndex": block_index(),
                                            "content": current_block["thinking"],
                                            "partial": cast("Any", output),
                                        }
                                    )
                                current_block = None

                            # Generate a unique ID when none is provided or the ID repeats.
                            provided_id = function_call.get("id")
                            needs_new_id = not provided_id or any(
                                block["type"] == "toolCall"
                                and block["id"] == provided_id
                                for block in output["content"]
                            )
                            # The TS adapter increments only when an ID is generated.
                            if needs_new_id:
                                tool_call_counter += 1
                                tool_call_id = (
                                    f"{function_call.get('name')}_"
                                    f"{int(time.time() * 1000)}_{tool_call_counter}"
                                )
                            else:
                                tool_call_id = cast("str", provided_id)
                            tool_call: dict[str, Any] = {
                                "type": "toolCall",
                                "id": tool_call_id,
                                "name": function_call.get("name") or "",
                                "arguments": function_call.get("args") or {},
                            }
                            if thought_signature_value := part.get("thoughtSignature"):
                                tool_call["thoughtSignature"] = thought_signature_value

                            output["content"].append(tool_call)
                            event_stream.push(
                                cast(
                                    "AssistantMessageEvent",
                                    {
                                        "type": "toolcall_start",
                                        "contentIndex": block_index(),
                                        "partial": cast("Any", output),
                                    },
                                )
                            )
                            event_stream.push(
                                cast(
                                    "AssistantMessageEvent",
                                    {
                                        "type": "toolcall_delta",
                                        "contentIndex": block_index(),
                                        "delta": json.dumps(
                                            tool_call["arguments"],
                                            separators=(",", ":"),
                                            ensure_ascii=False,
                                        ),
                                        "partial": cast("Any", output),
                                    },
                                )
                            )
                            event_stream.push(
                                cast(
                                    "AssistantMessageEvent",
                                    {
                                        "type": "toolcall_end",
                                        "contentIndex": block_index(),
                                        "toolCall": cast("ToolCall", tool_call),
                                        "partial": cast("Any", output),
                                    },
                                )
                            )

                    finish_reason = candidate.get("finishReason")
                    if finish_reason:
                        output["rawStopReason"] = finish_reason
                        output["stopReason"] = map_stop_reason(finish_reason)
                        if (
                            any(
                                block["type"] == "toolCall"
                                for block in output["content"]
                            )
                            and output["stopReason"] == "stop"
                        ):
                            output["stopReason"] = "toolUse"

                usage_metadata = chunk.get("usageMetadata")
                if isinstance(usage_metadata, dict):
                    prompt_tokens = usage_metadata.get("promptTokenCount") or 0
                    cached_tokens = usage_metadata.get("cachedContentTokenCount") or 0
                    candidates_tokens = usage_metadata.get("candidatesTokenCount") or 0
                    thoughts_tokens = usage_metadata.get("thoughtsTokenCount") or 0
                    output["usage"] = {
                        "input": prompt_tokens - cached_tokens,
                        "output": candidates_tokens + thoughts_tokens,
                        "cacheRead": cached_tokens,
                        "cacheWrite": 0,
                        "reasoning": thoughts_tokens,
                        "totalTokens": usage_metadata.get("totalTokenCount") or 0,
                        "cost": {
                            "input": 0,
                            "output": 0,
                            "cacheRead": 0,
                            "cacheWrite": 0,
                            "total": 0,
                        },
                    }
                    calculate_cost(
                        cast("Any", usage_model), cast("Usage", output["usage"])
                    )

            if current_block is not None:
                if current_block["type"] == "text":
                    event_stream.push(
                        {
                            "type": "text_end",
                            "contentIndex": block_index(),
                            "content": current_block["text"],
                            "partial": cast("Any", output),
                        }
                    )
                else:
                    event_stream.push(
                        {
                            "type": "thinking_end",
                            "contentIndex": block_index(),
                            "content": current_block["thinking"],
                            "partial": cast("Any", output),
                        }
                    )

            signal = options.get("signal")
            if signal is not None and signal.aborted:
                raise RuntimeError("Request was aborted")
            if output["stopReason"] == "pending":
                raise RuntimeError("Google Vertex stream ended without a finish reason")
            if output["stopReason"] in ("aborted", "error"):
                error_message = (
                    f"Provider stopped with: {output['rawStopReason']}"
                    if output.get("rawStopReason")
                    else "An unknown error occurred"
                )
                raise RuntimeError(error_message)

            event_stream.push(
                {
                    "type": "done",
                    "reason": cast("Any", output["stopReason"]),
                    "message": cast("Any", output),
                }
            )
            event_stream.end()
        except Exception as error:  # noqa: BLE001 - encoded in the stream, like the TS version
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


def stream_simple(
    model: Model[Literal["google-vertex"]],
    context: TranscriptContext,
    options: SimpleStreamOptions | None = None,
) -> AssistantMessageEventStream:
    options = options or {}
    base = cast(
        "GoogleVertexOptions",
        {
            **build_base_options(model, context, options),
            "toolChoice": options.get("toolChoice"),
        },
    )
    reasoning = options.get("reasoning")
    if not reasoning:
        base["thinking"] = {"enabled": False}
        return stream(model, context, base)

    clamped_reasoning = clamp_thinking_level(model, reasoning)
    if clamped_reasoning == "off":
        base["thinking"] = {"enabled": False}
        return stream(model, context, base)
    resolved_level = resolve_google_thinking_level(model, clamped_reasoning)

    if uses_google_thinking_level(model):
        base["thinking"] = {
            "enabled": True,
            "level": to_google_thinking_level(resolved_level),
        }
        return stream(model, context, base)

    base["thinking"] = {
        "enabled": True,
        "budgetTokens": get_google_budget(
            model, resolved_level, options.get("thinkingBudgets")
        ),
    }
    return stream(model, context, base)


__all__ = [
    "API_VERSION",
    "DEFAULT_BASE_URL",
    "GCP_VERTEX_CREDENTIALS_MARKER",
    "GoogleVertexClient",
    "GoogleVertexOptions",
    "GoogleVertexThinkingOptions",
    "base_url_includes_api_version",
    "build_params",
    "build_request_url",
    "create_client",
    "create_client_with_api_key",
    "get_google_budget",
    "is_placeholder_api_key",
    "resolve_api_key",
    "resolve_custom_base_url",
    "resolve_location",
    "resolve_project",
    "stream",
    "stream_simple",
    "to_request_body",
    "to_vertex_model_path",
    "tool_call_counter",
]

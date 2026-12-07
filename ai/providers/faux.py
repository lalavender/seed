"""测试和示例使用的确定性 faux provider."""

import asyncio
import copy
import json
import math
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Required, TypedDict, cast

from ..auth.types import ApiKeyAuth, ProviderAuth
from ..model.registry import CreateProviderOptions, Provider, create_provider
from ..types import (
    AssistantMessage,
    AssistantMessageEvent,
    DeferredCancelOptions,
    DeferredFetchOptions,
    DeferredHandle,
    Message,
    Model,
    SimpleStreamOptions,
    StreamOptions,
    TextContent,
    ThinkingContent,
    ToolCall,
    ToolResultMessage,
    TranscriptContext,
    Usage,
)
from ..utils.async_utils import maybe_await
from ..utils.streaming import (
    AssistantMessageEventStream,
    create_assistant_message_event_stream,
)
from ..utils.text import get_system_message_text

DEFAULT_API = "faux"
DEFAULT_PROVIDER = "faux"
DEFAULT_MODEL_ID = "faux-1"
DEFAULT_MODEL_NAME = "Faux Model"
DEFAULT_BASE_URL = "http://localhost:0"
DEFAULT_MIN_TOKEN_SIZE = 3
DEFAULT_MAX_TOKEN_SIZE = 5

DEFAULT_USAGE: Usage = {
    "input": 0,
    "output": 0,
    "cacheRead": 0,
    "cacheWrite": 0,
    "totalTokens": 0,
    "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0},
}


class FauxModelDefinition(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    id: Required[str]
    name: str
    reasoning: bool
    input: list[str]
    inputLimits: Any
    cost: dict[str, float]
    contextWindow: int
    maxTokens: int


type FauxContentBlock = TextContent | ThinkingContent | ToolCall


def faux_text(text: str) -> TextContent:
    """构造一个纯文本内容块，供脚本化响应直接嵌入."""
    return {"type": "text", "text": text}


def faux_thinking(thinking: str) -> ThinkingContent:
    """构造一个 thinking 内容块，用于驱动流式 thinking 事件."""
    return {"type": "thinking", "thinking": thinking}


def faux_tool_call(
    name: str, arguments_: dict[str, Any], options: dict[str, str] | None = None
) -> ToolCall:
    """构造一个工具调用块；未给 ``id`` 时生成一次性随机 id."""
    tool_call: ToolCall = {
        "type": "toolCall",
        "id": (options or {}).get("id") or random_id("tool"),
        "name": name,
        "arguments": arguments_,
    }
    return tool_call


def normalize_faux_assistant_content(
    content: str | FauxContentBlock | list[FauxContentBlock],
) -> list[FauxContentBlock]:
    """把字符串、单块或块列表统一成块列表，字符串按纯文本包装."""
    if isinstance(content, str):
        return [faux_text(content)]
    return content if isinstance(content, list) else [content]


def faux_assistant_message(
    content: str | FauxContentBlock | list[FauxContentBlock],
    options: dict[str, Any] | None = None,
) -> AssistantMessage:
    """构造一条 faux assistant 消息，默认以 ``stop`` 结束.

    ``options`` 里的 ``deferred`` / ``errorMessage`` / ``responseId`` 只在
    显式给出时写入，避免在正常响应上留下无关字段。
    """
    options = options or {}
    message: AssistantMessage = {
        "role": "assistant",
        "content": cast("Any", normalize_faux_assistant_content(content)),
        "api": DEFAULT_API,
        "provider": DEFAULT_PROVIDER,
        "model": DEFAULT_MODEL_ID,
        "usage": copy.deepcopy(DEFAULT_USAGE),
        "stopReason": options.get("stopReason") or "stop",
        "timestamp": options.get("timestamp") or int(time.time() * 1000),
    }
    for key in ("deferred", "errorMessage", "responseId"):
        if options.get(key) is not None:
            cast("dict[str, Any]", message)[key] = options[key]
    return message


@dataclass
class FauxProviderState:
    """假 provider 的可观测调用状态，供测试断言请求与取消是否发生过."""

    call_count: int = 0
    deferred_fetch_count: int = 0
    cancelled_deferred: list[DeferredHandle] = field(default_factory=list)


type FauxResponseFactory = Callable[
    [TranscriptContext, SimpleStreamOptions | None, FauxProviderState, Model[str]],
    AssistantMessage | Awaitable[AssistantMessage],
]
type FauxResponseStep = AssistantMessage | FauxResponseFactory


class FauxDeferredOptions(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    # 返回原始 handle 的 fetch 次数，之后脚本化
    # 响应才就绪。
    pendingFetches: int
    pollAfterMs: int


class FauxTokenSize(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    min: int
    max: int


class RegisterFauxProviderOptions(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    api: str
    provider: str
    models: list[FauxModelDefinition]
    deferred: FauxDeferredOptions
    tokensPerSecond: float
    tokenSize: FauxTokenSize


def estimate_tokens(text: str) -> int:
    """按每 4 字符 1 token 粗估；只要求确定性和可预测，不追求准确."""
    return math.ceil(len(text) / 4)


def random_id(prefix: str) -> str:
    """生成形如 ``<prefix>:<毫秒>:<随机数>`` 的一次性 id."""
    return f"{prefix}:{int(time.time() * 1000)}:{random.random():.12f}"[2:]


def content_to_text(content: Any) -> str:
    """把用户可见内容块压成文本；图片降级为 ``[image:类型:长度]`` 占位."""
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content:
        if block["type"] == "text":
            parts.append(block["text"])
        else:
            parts.append(f"[image:{block['mimeType']}:{len(block['data'])}]")
    return "\n".join(parts)


def assistant_content_to_text(content: list[Any]) -> str:
    """把 assistant 内容块压成文本，thinking 与工具调用各自参与计数."""
    parts: list[str] = []
    for block in content:
        if block["type"] == "text":
            parts.append(block["text"])
        elif block["type"] == "thinking":
            parts.append(block["thinking"])
        else:
            parts.append(
                f"{block['name']}:"
                + json.dumps(block.get("arguments") or {}, separators=(",", ":"))
            )
    return "\n".join(parts)


def tool_result_to_text(message: ToolResultMessage[Any]) -> str:
    """把工具结果渲染成文本，首行是工具名，便于在 token 估算里区分来源."""
    parts = [message["toolName"]]
    parts.extend(content_to_text([block]) for block in message["content"])
    return "\n".join(parts)


def message_to_text(message: Message) -> str:
    """按角色把一条消息渲染成文本；system 消息带上工具增删记录."""
    if message["role"] == "system":
        parts = [get_system_message_text(message)]
        parts.extend(
            f"tool-:{json.dumps(tool, separators=(',', ':'))}"
            for tool in message.get("toolsRemoved") or []
        )
        parts.extend(
            f"tool+:{json.dumps(tool, separators=(',', ':'))}"
            for tool in message.get("toolsAdded") or []
        )
        return "\n".join(part for part in parts if part)
    if message["role"] == "user":
        return content_to_text(message["content"])
    if message["role"] == "assistant":
        return assistant_content_to_text(cast("list[Any]", message["content"]))
    return tool_result_to_text(message)


def serialize_context(context: TranscriptContext) -> str:
    """把整段对话记录序列化成一段文本，作为 token 估算的输入."""
    return "\n\n".join(
        f"{message['role']}:{message_to_text(message)}"
        for message in context["messages"]
    )


def common_prefix_length(a: str, b: str) -> int:
    """返回两段文本的公共前缀长度，用于模拟 prompt 缓存命中."""
    length = min(len(a), len(b))
    index = 0
    while index < length and a[index] == b[index]:
        index += 1
    return index


def with_usage_estimate(
    message: AssistantMessage,
    context: TranscriptContext,
    options: StreamOptions | None,
    prompt_cache: dict[str, str],
) -> AssistantMessage:
    """给消息挂上预估 usage，并按 session 模拟缓存读写的拆分.

    同一 session 再次请求时，与上次 prompt 的公共前缀计入 ``cacheRead``，
    其余计入 ``cacheWrite``；``cacheRetention`` 为 ``none`` 时完全跳过缓存。
    """
    prompt_text = serialize_context(context)
    prompt_tokens = estimate_tokens(prompt_text)
    output_tokens = estimate_tokens(
        assistant_content_to_text(cast("list[Any]", message["content"]))
    )
    input_tokens = prompt_tokens
    cache_read = 0
    cache_write = 0
    session_id = (options or {}).get("sessionId")

    if session_id and (options or {}).get("cacheRetention") != "none":
        previous_prompt = prompt_cache.get(session_id)
        if previous_prompt:
            cached_chars = common_prefix_length(previous_prompt, prompt_text)
            cache_read = estimate_tokens(previous_prompt[:cached_chars])
            cache_write = estimate_tokens(prompt_text[cached_chars:])
            input_tokens = max(0, prompt_tokens - cache_read)
        else:
            cache_write = prompt_tokens
        prompt_cache[session_id] = prompt_text

    return {
        **message,
        "usage": {
            "input": input_tokens,
            "output": output_tokens,
            "cacheRead": cache_read,
            "cacheWrite": cache_write,
            "totalTokens": input_tokens + output_tokens + cache_read + cache_write,
            "cost": {
                "input": 0,
                "output": 0,
                "cacheRead": 0,
                "cacheWrite": 0,
                "total": 0,
            },
        },
    }


def split_string_by_token_size(
    text: str, min_token_size: int, max_token_size: int
) -> list[str]:
    """把文本切成随机大小的分片，用于构造大小不一的流式增量."""
    chunks: list[str] = []
    index = 0
    while index < len(text):
        token_size = min_token_size + math.floor(
            random.random() * (max_token_size - min_token_size + 1)
        )
        char_size = max(1, token_size * 4)
        chunks.append(text[index : index + char_size])
        index += char_size
    return chunks if chunks else [""]


def clone_message(
    message: AssistantMessage, api: str, provider: str, model_id: str
) -> AssistantMessage:
    """深拷贝消息并改写归属字段，避免调用方改到脚本里预置的对象."""
    cloned = copy.deepcopy(message)
    cloned["api"] = api
    cloned["provider"] = provider
    cloned["model"] = model_id
    if cloned.get("timestamp") is None:
        cloned["timestamp"] = int(time.time() * 1000)
    if cloned.get("usage") is None:
        cloned["usage"] = copy.deepcopy(DEFAULT_USAGE)
    return cloned


def create_deferred_message(
    model: Model[str], handle: DeferredHandle
) -> AssistantMessage:
    """构造 ``deferred`` 暂停态消息，携带后续 fetch 所需的 handle."""
    return {
        "role": "assistant",
        "content": [],
        "api": model["api"],
        "provider": model["provider"],
        "model": model["id"],
        "usage": copy.deepcopy(DEFAULT_USAGE),
        "stopReason": "deferred",
        "deferred": handle,
        "timestamp": int(time.time() * 1000),
    }


def create_error_message(
    error: BaseException, api: str, provider: str, model_id: str
) -> AssistantMessage:
    """把异常包装成 ``error`` 终态消息；异常无消息时退回类名."""
    return {
        "role": "assistant",
        "content": [],
        "api": api,
        "provider": provider,
        "model": model_id,
        "usage": copy.deepcopy(DEFAULT_USAGE),
        "stopReason": "error",
        "errorMessage": str(error) or type(error).__name__,
        "timestamp": int(time.time() * 1000),
    }


def create_aborted_message(partial: AssistantMessage) -> AssistantMessage:
    """把已产出的部分消息转成 ``aborted`` 终态，保留已有的内容块."""
    return {
        **partial,
        "stopReason": "aborted",
        "errorMessage": "Request was aborted",
        "timestamp": int(time.time() * 1000),
    }


async def schedule_chunk(chunk: str, tokens_per_second: float | None) -> None:
    """按目标速率让出一个分片的时长；速率未设或不大于 0 时只让出控制权."""
    if not tokens_per_second or tokens_per_second <= 0:
        await asyncio.sleep(0)
        return
    delay_ms = (estimate_tokens(chunk) / tokens_per_second) * 1000
    await asyncio.sleep(delay_ms / 1000)


async def stream_with_deltas(
    stream: AssistantMessageEventStream,
    message: AssistantMessage,
    min_token_size: int,
    max_token_size: int,
    tokens_per_second: float | None,
    signal: Any,
) -> None:
    """按内容块类型逐个产出流式事件，并让 abort 信号在任意分片处生效.

    每个分片发送前都检查 ``signal``，中断时以 ``aborted`` 终态关闭流，
    已产出的部分内容保留在消息里。
    """
    partial: AssistantMessage = {
        **message,
        "content": [],
        "stopReason": "pending",
    }

    def abort() -> None:
        aborted = create_aborted_message(partial)
        stream.push({"type": "error", "reason": "aborted", "error": aborted})
        stream.end(aborted)

    if signal is not None and signal.aborted:
        abort()
        return

    stream.push({"type": "start", "partial": cast("Any", {**partial})})

    for index, block in enumerate(message["content"]):
        if signal is not None and signal.aborted:
            abort()
            return

        if block["type"] == "thinking":
            partial["content"] = [
                *partial["content"],
                {"type": "thinking", "thinking": ""},
            ]
            stream.push(
                {
                    "type": "thinking_start",
                    "contentIndex": index,
                    "partial": cast("Any", {**partial}),
                }
            )
            for chunk in split_string_by_token_size(
                block["thinking"], min_token_size, max_token_size
            ):
                await schedule_chunk(chunk, tokens_per_second)
                if signal is not None and signal.aborted:
                    abort()
                    return
                cast("ThinkingContent", partial["content"][index])["thinking"] += chunk
                stream.push(
                    {
                        "type": "thinking_delta",
                        "contentIndex": index,
                        "delta": chunk,
                        "partial": cast("Any", {**partial}),
                    }
                )
            stream.push(
                {
                    "type": "thinking_end",
                    "contentIndex": index,
                    "content": block["thinking"],
                    "partial": cast("Any", {**partial}),
                }
            )
            continue

        if block["type"] == "text":
            partial["content"] = [*partial["content"], {"type": "text", "text": ""}]
            stream.push(
                {
                    "type": "text_start",
                    "contentIndex": index,
                    "partial": cast("Any", {**partial}),
                }
            )
            for chunk in split_string_by_token_size(
                block["text"], min_token_size, max_token_size
            ):
                await schedule_chunk(chunk, tokens_per_second)
                if signal is not None and signal.aborted:
                    abort()
                    return
                cast("TextContent", partial["content"][index])["text"] += chunk
                stream.push(
                    {
                        "type": "text_delta",
                        "contentIndex": index,
                        "delta": chunk,
                        "partial": cast("Any", {**partial}),
                    }
                )
            stream.push(
                {
                    "type": "text_end",
                    "contentIndex": index,
                    "content": block["text"],
                    "partial": cast("Any", {**partial}),
                }
            )
            continue

        partial["content"] = [
            *partial["content"],
            {
                "type": "toolCall",
                "id": block["id"],
                "name": block["name"],
                "arguments": {},
            },
        ]
        stream.push(
            cast(
                "AssistantMessageEvent",
                {
                    "type": "toolcall_start",
                    "contentIndex": index,
                    "partial": cast("Any", {**partial}),
                },
            )
        )
        for chunk in split_string_by_token_size(
            json.dumps(block.get("arguments") or {}, separators=(",", ":")),
            min_token_size,
            max_token_size,
        ):
            await schedule_chunk(chunk, tokens_per_second)
            if signal is not None and signal.aborted:
                abort()
                return
            stream.push(
                cast(
                    "AssistantMessageEvent",
                    {
                        "type": "toolcall_delta",
                        "contentIndex": index,
                        "delta": chunk,
                        "partial": cast("Any", {**partial}),
                    },
                )
            )
        cast("ToolCall", partial["content"][index])["arguments"] = block["arguments"]
        stream.push(
            cast(
                "AssistantMessageEvent",
                {
                    "type": "toolcall_end",
                    "contentIndex": index,
                    "toolCall": block,
                    "partial": cast("Any", {**partial}),
                },
            )
        )

    if message["stopReason"] == "pending":
        raise RuntimeError("Faux response ended without a stop reason")
    if message["stopReason"] in ("error", "aborted"):
        stream.push(
            {
                "type": "error",
                "reason": cast("Any", message["stopReason"]),
                "error": message,
            }
        )
        stream.end(message)
        return

    stream.push(
        {
            "type": "done",
            "reason": cast("Any", message["stopReason"]),
            "message": message,
        }
    )
    stream.end(message)


class FauxCore:
    """``fauxProvider()`` 共享的脚本化 provider 实现."""

    def __init__(self, options: RegisterFauxProviderOptions | None = None) -> None:
        """按选项准备模型定义、分片大小与延迟响应队列."""
        options = options or {}
        self.api = options.get("api") or random_id(DEFAULT_API)
        self.provider = options.get("provider") or DEFAULT_PROVIDER
        token_size = options.get("tokenSize") or {}
        self.min_token_size = max(
            1,
            min(
                token_size.get("min") or DEFAULT_MIN_TOKEN_SIZE,
                token_size.get("max") or DEFAULT_MAX_TOKEN_SIZE,
            ),
        )
        self.max_token_size = max(
            self.min_token_size, token_size.get("max") or DEFAULT_MAX_TOKEN_SIZE
        )
        self.tokens_per_second = options.get("tokensPerSecond")
        self._deferred_options = options.get("deferred") or {}
        self._pending_responses: list[FauxResponseStep] = []
        self._prompt_cache: dict[str, str] = {}
        self._deferred_responses: dict[str, dict[str, Any]] = {}
        self.state = FauxProviderState()

        definitions = options.get("models") or [
            {
                "id": DEFAULT_MODEL_ID,
                "name": DEFAULT_MODEL_NAME,
                "reasoning": False,
                "input": ["text", "image"],
                "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                "contextWindow": 128000,
                "maxTokens": 16384,
            }
        ]
        self.models = [
            cast(
                "Model[Any]",
                {
                    "id": definition["id"],
                    "name": definition.get("name") or definition["id"],
                    "api": self.api,
                    "provider": self.provider,
                    "baseUrl": DEFAULT_BASE_URL,
                    "reasoning": definition.get("reasoning") or False,
                    "input": definition.get("input") or ["text", "image"],
                    "inputLimits": definition.get("inputLimits"),
                    "cost": definition.get("cost")
                    or {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                    "contextWindow": definition.get("contextWindow") or 128000,
                    "maxTokens": definition.get("maxTokens") or 16384,
                },
            )
            for definition in definitions
        ]

    async def resolve_response(
        self,
        step: FauxResponseStep,
        context: TranscriptContext,
        stream_options: SimpleStreamOptions | None,
        request_model: Model[str],
    ) -> AssistantMessage:
        """把脚本化响应解析成消息，并挂上用量估算与本次请求的归属字段."""
        resolved = (
            await maybe_await(step(context, stream_options, self.state, request_model))
            if callable(step)
            else step
        )
        return with_usage_estimate(
            clone_message(resolved, self.api, self.provider, request_model["id"]),
            context,
            stream_options,
            self._prompt_cache,
        )

    def stream(
        self,
        request_model: Model[str],
        context: TranscriptContext,
        stream_options: SimpleStreamOptions | None = None,
    ) -> AssistantMessageEventStream:
        """取出下一个脚本化响应并流式产出；队列为空时给出错误终态."""
        outer = create_assistant_message_event_stream()
        step = self._pending_responses.pop(0) if self._pending_responses else None
        self.state.call_count += 1

        async def run() -> None:
            """把队列里的下一步驱动成事件流；任何异常都编码成 error 终态."""
            try:
                on_response = (stream_options or {}).get("onResponse")
                if on_response is not None:
                    await maybe_await(
                        on_response({"status": 200, "headers": {}}, request_model)
                    )
                if step is None:
                    message = create_error_message(
                        RuntimeError("No more faux responses queued"),
                        self.api,
                        self.provider,
                        request_model["id"],
                    )
                    message = with_usage_estimate(
                        message, context, stream_options, self._prompt_cache
                    )
                    outer.push({"type": "error", "reason": "error", "error": message})
                    outer.end(message)
                    return

                if (stream_options or {}).get("deferred"):
                    handle: DeferredHandle = {
                        "provider": request_model["provider"],
                        "modelId": request_model["id"],
                        "api": request_model["api"],
                        "id": random_id("deferred"),
                    }
                    if (
                        poll_after_ms_value := self._deferred_options.get("pollAfterMs")
                    ) is not None:
                        handle["pollAfterMs"] = poll_after_ms_value
                    self._deferred_responses[handle["id"]] = {
                        "handle": handle,
                        "step": step,
                        "context": context,
                        "options": stream_options,
                        "model": request_model,
                        "pendingFetches": max(
                            0,
                            math.floor(
                                self._deferred_options.get("pendingFetches") or 0
                            ),
                        ),
                        "cancelled": False,
                    }
                    await stream_with_deltas(
                        outer,
                        create_deferred_message(request_model, handle),
                        self.min_token_size,
                        self.max_token_size,
                        self.tokens_per_second,
                        (stream_options or {}).get("signal"),
                    )
                    return

                message = await self.resolve_response(
                    step, context, stream_options, request_model
                )
                await stream_with_deltas(
                    outer,
                    message,
                    self.min_token_size,
                    self.max_token_size,
                    self.tokens_per_second,
                    (stream_options or {}).get("signal"),
                )
            except Exception as error:  # noqa: BLE001 - 编码在流中
                message = create_error_message(
                    error, self.api, self.provider, request_model["id"]
                )
                outer.push({"type": "error", "reason": "error", "error": message})
                outer.end(message)

        asyncio.get_running_loop().create_task(run())
        return outer

    def stream_simple(
        self,
        stream_model: Model[str],
        context: TranscriptContext,
        stream_options: SimpleStreamOptions | None = None,
    ) -> AssistantMessageEventStream:
        """简单入口：与 :meth:`stream` 完全等价，供只需要基本选项的调用方使用."""
        return self.stream(stream_model, context, stream_options)

    def fetch_deferred(
        self,
        request_model: Model[str],
        handle: DeferredHandle,
        fetch_options: DeferredFetchOptions | None = None,
    ) -> AssistantMessageEventStream:
        """拉取延迟响应；未到就绪次数、已取消或 handle 不匹配时给出错误终态."""
        outer = create_assistant_message_event_stream()
        self.state.deferred_fetch_count += 1

        async def run() -> None:
            """把延迟响应驱动成事件流；handle 无效或已取消时给出 error 终态."""
            try:
                on_response = (fetch_options or {}).get("onResponse")
                if on_response is not None:
                    await maybe_await(
                        on_response({"status": 200, "headers": {}}, request_model)
                    )
                entry = self._deferred_responses.get(handle["id"])
                if (
                    entry is None
                    or entry["handle"]["provider"] != handle["provider"]
                    or entry["handle"]["modelId"] != handle["modelId"]
                    or entry["handle"]["api"] != handle["api"]
                ):
                    raise RuntimeError(
                        f"Unknown faux deferred response: {handle['id']}"
                    )
                if entry["cancelled"]:
                    raise RuntimeError(
                        f"Faux deferred response was cancelled: {handle['id']}"
                    )

                if entry["pendingFetches"] > 0:
                    entry["pendingFetches"] -= 1
                    await stream_with_deltas(
                        outer,
                        create_deferred_message(request_model, entry["handle"]),
                        self.min_token_size,
                        self.max_token_size,
                        self.tokens_per_second,
                        (fetch_options or {}).get("signal"),
                    )
                    return

                if entry.get("final") is None:
                    submission_options = {
                        key: value
                        for key, value in (entry["options"] or {}).items()
                        if key not in ("deferred", "signal", "onResponse")
                    }
                    try:
                        entry["final"] = await self.resolve_response(
                            entry["step"],
                            entry["context"],
                            cast("SimpleStreamOptions", submission_options),
                            entry["model"],
                        )
                    except Exception as error:  # noqa: BLE001 - 作为消息报告
                        entry["final"] = create_error_message(
                            error, self.api, self.provider, entry["model"]["id"]
                        )
                await stream_with_deltas(
                    outer,
                    entry["final"],
                    self.min_token_size,
                    self.max_token_size,
                    self.tokens_per_second,
                    (fetch_options or {}).get("signal"),
                )
            except Exception as error:  # noqa: BLE001 - 编码在流中
                message = create_error_message(
                    error, self.api, self.provider, request_model["id"]
                )
                outer.push({"type": "error", "reason": "error", "error": message})
                outer.end(message)

        asyncio.get_running_loop().create_task(run())
        return outer

    async def cancel_deferred(
        self,
        request_model: Model[str],
        handle: DeferredHandle,
        cancel_options: DeferredCancelOptions | None = None,
    ) -> None:
        """取消一个延迟响应：记录到状态里，使后续 fetch 明确报错."""
        self.state.cancelled_deferred.append(copy.deepcopy(handle))
        entry = self._deferred_responses.get(handle["id"])
        if entry is not None:
            entry["cancelled"] = True
        on_response = (cancel_options or {}).get("onResponse")
        if on_response is not None:
            await maybe_await(
                on_response({"status": 200, "headers": {}}, request_model)
            )

    def get_model(self, requested_model_id: str | None = None) -> Model[str] | None:
        """按 id 查模型；不传时返回第一个，查不到返回 None."""
        if not requested_model_id:
            return self.models[0]
        return next(
            (model for model in self.models if model["id"] == requested_model_id),
            None,
        )

    def set_responses(self, responses: list[FauxResponseStep]) -> None:
        """替换待发响应队列."""
        self._pending_responses = list(responses)

    def append_responses(self, responses: list[FauxResponseStep]) -> None:
        """追加待发响应，保留队列里已有的条目."""
        self._pending_responses.extend(responses)

    def get_pending_response_count(self) -> int:
        """返回尚未被消费的脚本化响应条数."""
        return len(self._pending_responses)


@dataclass
class FauxProviderHandle:
    """注册后的假 provider 句柄，暴露驱动脚本与查询状态的入口."""

    provider: Provider
    api: str
    models: list[Model[Any]]
    get_model: Callable[[str | None], Model[str] | None]
    state: FauxProviderState
    set_responses: Callable[[list[FauxResponseStep]], None]
    append_responses: Callable[[list[FauxResponseStep]], None]
    get_pending_response_count: Callable[[], int]


def faux_provider(
    options: RegisterFauxProviderOptions | None = None,
) -> FauxProviderHandle:
    """基于显式 ``Models`` 集合构建的测试用 faux provider."""
    core = FauxCore(options)

    async def resolve(_input: Any) -> Any:
        return {"auth": {}}

    provider = create_provider(
        CreateProviderOptions(
            id=core.provider,
            auth=ProviderAuth(api_key=ApiKeyAuth(name="Faux", resolve=resolve)),
            models=core.models,
            api=cast("Any", core),
        )
    )
    return FauxProviderHandle(
        provider=provider,
        api=core.api,
        models=core.models,
        get_model=core.get_model,
        state=core.state,
        set_responses=core.set_responses,
        append_responses=core.append_responses,
        get_pending_response_count=core.get_pending_response_count,
    )

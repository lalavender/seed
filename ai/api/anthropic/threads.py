"""Anthropic message threads 状态与请求."""

import json
import time
from dataclasses import dataclass
from typing import Any, Literal, TypedDict, cast

from ...session_resources import register_session_resource_cleanup
from ...types import Model
from ...utils.diagnostics import append_assistant_message_diagnostic
from ...utils.text import short_hash
from ..transform_messages import transform_messages
from ..transport import HttpStatusError
from .convert import convert_messages, normalize_tool_call_id

# ---------------------------------------------------------------------------
# 消息线程
# ---------------------------------------------------------------------------


class ThreadEntry(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    # 上一次完整请求中的消息数，加上转换后的回复。
    prefixCount: int
    # 请求设置和这些消息的 `hashThreadPrefix()`。
    prefixHash: str
    # 要继续的回复 ID。
    replyId: str


#: 按会话记录：下一次请求可从何处继续；端点
#: 拒绝 threads 后为 "off"。
thread_state: dict[str, ThreadEntry | str] = {}
MAX_THREAD_STATE_ENTRIES = 10_000

#: 新 thread 可修复的 `continue` 拒绝：过期、竞态，或固定
#: 设置发生变化。
NEW_THREAD_ERRORS = {
    "thread_not_found",
    "thread_already_continued",
    "thread_continue_in_flight",
    "thread_fingerprint_mismatch",
}


def set_thread_state(session_id: str, value: ThreadEntry | str) -> None:
    """设置会话的 thread 状态，最多保留 ``MAX_THREAD_STATE_ENTRIES`` 条."""
    thread_state.pop(session_id, None)
    thread_state[session_id] = value
    if len(thread_state) > MAX_THREAD_STATE_ENTRIES:
        oldest = next(iter(thread_state), None)
        if oldest is not None:
            thread_state.pop(oldest, None)


def _cleanup_thread_state(session_id: str | None) -> None:
    if session_id:
        thread_state.pop(session_id, None)
    else:
        thread_state.clear()


register_session_resource_cleanup(_cleanup_thread_state)

_SKIP = object()


def _normalize_for_thread_hash(key: str | None, value: Any) -> Any:
    # 缓存标记不改变消息含义，但它们会在
    # 请求之间移动，因此不参与哈希。
    if key == "cache_control":
        return _SKIP
    # 最新 user 消息的字符串内容在带有缓存标记时
    # 作为单个文本块发送；下一次请求会以字符串发送同一条消息。
    if key == "content" and isinstance(value, str):
        return [{"type": "text", "text": value}]
    if isinstance(value, dict):
        return {
            child_key: normalized
            for child_key, child_value in value.items()
            if (normalized := _normalize_for_thread_hash(child_key, child_value))
            is not _SKIP
        }
    if isinstance(value, list):
        return [_normalize_for_thread_hash(None, item) for item in value]
    return value


def hash_thread_prefix(
    model: Model[Literal["anthropic-messages"]],
    params: dict[str, Any],
    messages: list[Any],
) -> str:
    """对 `continue` 所依赖的内容计算哈希：固定设置加上暂存消息.

    结果只与内存中的 ``prefixHash`` 比较，不发给 provider。
    """
    settings = json.dumps(
        [
            model["provider"],
            model["baseUrl"],
            params.get("model"),
            params.get("system"),
            params.get("tools"),
            params.get("thinking"),
            params.get("output_config"),
            params.get("tool_choice"),
            params.get("betas"),
            params.get("fallbacks"),
        ],
        separators=(",", ":"),
    )
    conversation = json.dumps(
        _normalize_for_thread_hash(None, messages), separators=(",", ":"), default=str
    )
    return short_hash(settings + conversation)


@dataclass
class PreparedThreadRequest:
    """已绑定会话的线程请求，请求体里已插入 create 型 thread 字段."""

    session_id: str
    body: dict[str, Any]


def create_thread_request(
    session_id: str, params: dict[str, Any]
) -> PreparedThreadRequest:
    return PreparedThreadRequest(session_id, {**params, "thread": {"type": "create"}})


def prepare_thread_request(
    model: Model[Literal["anthropic-messages"]],
    session_id: str,
    params: dict[str, Any],
) -> PreparedThreadRequest | None:
    state = thread_state.get(session_id)
    if state == "off":
        return None
    messages = params.get("messages") or []
    if (
        isinstance(state, dict)
        and len(messages) > state["prefixCount"]
        and hash_thread_prefix(model, params, messages[: state["prefixCount"]])
        == state["prefixHash"]
    ):
        # 每条回复只能续接一次；删除也能阻止并发
        # 请求尝试续接。
        thread_state.pop(session_id, None)
        rest = {
            key: value
            for key, value in params.items()
            if key not in ("system", "tools")
        }
        return PreparedThreadRequest(
            session_id,
            {
                **rest,
                "messages": messages[state["prefixCount"] :],
                "thread": {"type": "continue", "previous_message_id": state["replyId"]},
            },
        )
    return create_thread_request(session_id, params)


def get_thread_error_code(error: BaseException) -> str | None:
    """Anthropic 放在 thread 拒绝的 ``error.details`` 中的 ``error_code``."""
    body = getattr(error, "body", None)
    if not isinstance(body, str):
        return None
    try:
        parsed = json.loads(body)
    except ValueError:
        return None
    code = (
        parsed.get("error", {}).get("details", {}).get("error_code")
        if isinstance(parsed, dict)
        else None
    )
    return code if isinstance(code, str) else None


def _api_error_message(error: BaseException) -> str:
    body = getattr(error, "body", None)
    if isinstance(body, str):
        try:
            parsed = json.loads(body)
        except ValueError:
            return str(error)
        message = (
            parsed.get("error", {}).get("message") if isinstance(parsed, dict) else None
        )
        if isinstance(message, str):
            return message
    return str(error)


def _api_error_type(error: BaseException) -> str | None:
    body = getattr(error, "body", None)
    if isinstance(body, str):
        try:
            parsed = json.loads(body)
        except ValueError:
            return None
        type_ = (
            parsed.get("error", {}).get("type") if isinstance(parsed, dict) else None
        )
        return type_ if isinstance(type_, str) else None
    return None


async def send_thread_request(
    thread: PreparedThreadRequest,
    params: dict[str, Any],
    send: Any,
    output: dict[str, Any],
    signal: Any = None,
) -> dict[str, Any]:
    """发送 thread 请求；若拒绝与 thread 有关，则重发一次."""
    try:
        return {"response": await send(thread.body), "thread": thread}
    except HttpStatusError as error:
        if signal is not None and signal.aborted:
            raise
        error_code = get_thread_error_code(error)
        start_new_thread = error_code is not None and error_code in NEW_THREAD_ERRORS
        # 该端点无法使用 threads：它无法为本次请求建立 thread，或者
        # 不认识 `thread` 字段并会在无错误码的情况下拒绝。
        threads_unsupported = error_code == "thread_unsupported_request" or (
            error_code is None
            and error.status == 400
            and "thread" in _api_error_message(error)
        )
        if not start_new_thread and not threads_unsupported:
            raise
        # 在重发前记录，因此重发失败时仍保留。
        append_assistant_message_diagnostic(
            output,
            {
                "type": "anthropic_thread_fallback",
                "timestamp": int(time.time() * 1000),
                "error": {"message": _api_error_message(error)},
                "details": {"reason": error_code or str(error.status)},
            },
        )
        if start_new_thread:
            created = create_thread_request(thread.session_id, params)
            return {"response": await send(created.body), "thread": created}
        # 启用 threads beta 时，不带 `thread` 的请求是普通请求。
        response = await send(params)
        set_thread_state(thread.session_id, "off")
        return {"response": response, "thread": None}


def record_thread_reply(
    model: Model[Literal["anthropic-messages"]],
    thread: PreparedThreadRequest,
    params: dict[str, Any],
    output: dict[str, Any],
    is_o_auth: bool,
    allow_empty_signature: bool,
) -> None:
    """记录会话下一次请求可以继续的位置."""
    # 只有回退模型作答时才会设置 `responseModel`；服务器不会
    # 存储这些回复，因此它们无法续接。
    if output.get("responseId") is None or output.get("responseModel") is not None:
        return
    # 按下一次请求的方式转换回复，只保留 assistant
    # 消息（transformMessages 会为末尾的工具调用补占位结果）。
    transformed = transform_messages(
        [cast("Any", output)],
        cast("Model[Any]", model),
        lambda id, _m, _s: normalize_tool_call_id(id),
    )
    reply = [
        message
        for message in convert_messages(
            transformed, is_o_auth, allow_empty_signature=allow_empty_signature
        ).messages
        if message.get("role") == "assistant"
    ]
    prefix = [*(params.get("messages") or []), *reply]
    set_thread_state(
        thread.session_id,
        {
            "prefixCount": len(prefix),
            "prefixHash": hash_thread_prefix(model, params, prefix),
            "replyId": output["responseId"],
        },
    )

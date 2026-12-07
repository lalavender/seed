"""Claude 会在 Anthropic API 和 Bedrock 上以这些消息之一拒绝严格工具超出限制的请求。观察到的限制：20 个严格工具，以及所有严格工具合计 16 个可选或联合类型参数."""

from ...session_resources import register_session_resource_cleanup

STRICT_TOOL_LIMIT_ERROR_MESSAGES = [
    "The compiled grammar is too large",
    "Too many strict tools (",
    "Schemas contains too many parameters with union types (",
]

#: 严格工具超出 Claude 限制而被拒绝的会话。它们后续
#: 请求会直接把 `strict: "prefer"` 工具以非严格模式发送。
_sessions_over_strict_tool_limits: set[str] = set()
MAX_SESSIONS_OVER_STRICT_TOOL_LIMITS = 10_000


def is_strict_tool_limit_error_message(message: str) -> bool:
    """provider 错误消息是否表示请求的严格工具超出了 provider 的限制."""
    return any(
        limit_message in message for limit_message in STRICT_TOOL_LIMIT_ERROR_MESSAGES
    )


def mark_strict_tool_limits_exceeded(session_id: str | None) -> None:
    """记录某个会话的严格工具超出了 Claude 的限制；没有会话时为空操作."""
    if session_id is None:
        return
    _sessions_over_strict_tool_limits.add(session_id)
    if len(_sessions_over_strict_tool_limits) > MAX_SESSIONS_OVER_STRICT_TOOL_LIMITS:
        # set 保持插入顺序；丢弃最旧的会话。
        oldest = next(iter(_sessions_over_strict_tool_limits), None)
        if oldest is not None:
            _sessions_over_strict_tool_limits.discard(oldest)


def has_exceeded_strict_tool_limits(session_id: str | None) -> bool:
    """该会话此前的请求是否曾因严格工具被拒绝."""
    return session_id is not None and session_id in _sessions_over_strict_tool_limits


def _cleanup(session_id: str | None) -> None:
    if session_id:
        _sessions_over_strict_tool_limits.discard(session_id)
    else:
        _sessions_over_strict_tool_limits.clear()


register_session_resource_cleanup(_cleanup)

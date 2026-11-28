"""Claude rejects (on the Anthropic API and on Bedrock) a request whose strict tools
exceed its limits with one of these messages. Observed limits: 20 strict tools,
and 16 optional or union-typed parameters across all strict tools.
"""

from ..session_resources import register_session_resource_cleanup

STRICT_TOOL_LIMIT_ERROR_MESSAGES = [
    "The compiled grammar is too large",
    "Too many strict tools (",
    "Schemas contains too many parameters with union types (",
]

#: Sessions whose strict tools Claude rejected for exceeding its limits. Their later
#: requests send `strict: "prefer"` tools non-strict right away.
_sessions_over_strict_tool_limits: set[str] = set()
MAX_SESSIONS_OVER_STRICT_TOOL_LIMITS = 10_000


def is_strict_tool_limit_error_message(message: str) -> bool:
    """Whether a provider error message says the request's strict tools exceed the provider's limits."""
    return any(
        limit_message in message for limit_message in STRICT_TOOL_LIMIT_ERROR_MESSAGES
    )


def mark_strict_tool_limits_exceeded(session_id: str | None) -> None:
    """Record that a session's strict tools exceeded Claude's limits; no-op without a session."""
    if session_id is None:
        return
    _sessions_over_strict_tool_limits.add(session_id)
    if len(_sessions_over_strict_tool_limits) > MAX_SESSIONS_OVER_STRICT_TOOL_LIMITS:
        # A set keeps insertion order; drop the oldest session.
        oldest = next(iter(_sessions_over_strict_tool_limits), None)
        if oldest is not None:
            _sessions_over_strict_tool_limits.discard(oldest)


def has_exceeded_strict_tool_limits(session_id: str | None) -> bool:
    """Whether an earlier request of this session had its strict tools rejected."""
    return session_id is not None and session_id in _sessions_over_strict_tool_limits


def _cleanup(session_id: str | None) -> None:
    if session_id:
        _sessions_over_strict_tool_limits.discard(session_id)
    else:
        _sessions_over_strict_tool_limits.clear()


register_session_resource_cleanup(_cleanup)

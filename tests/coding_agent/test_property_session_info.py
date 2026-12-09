"""会话列表的时间戳单位必须统一为 UTC 秒。"""

from hypothesis import given, settings
from hypothesis import strategies as st

try:
    from agent.harness.session.manager import get_message_activity_time
except ImportError:  # pragma: no cover - 父提交使用旧模块路径
    from coding_agent.core.session_manager import get_message_activity_time


@settings(max_examples=50, deadline=None)
@given(milliseconds=st.integers(min_value=0, max_value=10**13))
def test_message_timestamp_milliseconds_are_converted_to_seconds(
    milliseconds: int,
) -> None:
    """消息时间戳是毫秒；活动时间必须返回秒。"""
    entry = {
        "message": {
            "role": "user",
            "content": [{"type": "text", "text": "hi"}],
            "timestamp": milliseconds,
        },
        "timestamp": "2026-01-01T00:00:00.000Z",
    }
    assert get_message_activity_time(entry) == milliseconds / 1000


@settings(max_examples=20, deadline=None)
@given(
    milliseconds=st.one_of(
        st.just(float("nan")),
        st.just(float("inf")),
        st.just(float("-inf")),
    )
)
def test_non_finite_timestamp_falls_back_to_entry_time(milliseconds: float) -> None:
    """NaN/Infinity 不能进入 datetime；回退到条目时间。"""
    entry = {
        "message": {"role": "user", "content": [], "timestamp": milliseconds},
        "timestamp": "2026-01-01T00:00:00.000Z",
    }
    assert get_message_activity_time(entry) == 1767225600.0

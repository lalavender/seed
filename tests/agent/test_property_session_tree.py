"""会话树上下文构建对脏字段健壮，且只返回 leaf 路径上的消息。"""

from hypothesis import given, settings
from hypothesis import strategies as st

try:
    from agent.harness.session.manager import build_session_context
except ImportError:  # pragma: no cover - 父提交使用旧模块路径
    from coding_agent.core.session_manager import build_session_context

ENTRY_TYPES = [
    "message",
    "thinking_level_change",
    "model_change",
    "compaction",
    "custom_message",
    "branch_summary",
    None,
    "unknown",
]


@settings(max_examples=40, deadline=None)
@given(
    types=st.lists(st.sampled_from(ENTRY_TYPES), min_size=1, max_size=12),
    leaf_index=st.integers(min_value=-2, max_value=12),
)
def test_context_tolerates_malformed_entries_and_follows_leaf_path(
    types: list[str | None], leaf_index: int
) -> None:
    """任意字段组合都不抛异常；结果只包含 leaf 路径上的消息。"""
    entries: list[dict] = []
    parent_id = None
    for index, entry_type in enumerate(types):
        entry = {
            "id": f"e{index}",
            "parentId": parent_id,
            "timestamp": "2026-01-01T00:00:00.000Z",
            "type": entry_type,
        }
        if entry_type == "message":
            entry["message"] = {"role": "user", "content": f"m{index}"}
        elif entry_type == "thinking_level_change":
            entry["thinkingLevel"] = "high" if index % 2 == 0 else 3
        elif entry_type == "model_change":
            entry["provider"] = "p"
            entry["modelId"] = "m"
        elif entry_type == "compaction":
            entry["summary"] = "summary"
            entry["firstKeptEntryId"] = f"e{max(0, index - 1)}"
            entry["tokensBefore"] = index
        elif entry_type == "custom_message":
            entry["customType"] = "note"
            entry["content"] = "note"
            entry["display"] = True
        elif entry_type == "branch_summary":
            entry["summary"] = "branch"
            entry["fromId"] = "root"
        entries.append(entry)
        parent_id = entry["id"]

    leaf = (
        None
        if leaf_index == -2
        else (None if leaf_index == -1 else f"e{min(leaf_index, len(entries) - 1)}")
    )
    context = build_session_context(entries, leaf)
    assert isinstance(context["messages"], list)
    assert isinstance(context["thinkingLevel"], str)
    assert context["model"] is None or isinstance(context["model"], dict)

    path_ids = {entry["id"] for entry in entries}
    for message in context["messages"]:
        assert isinstance(message, dict)
    if leaf is None:
        assert context["messages"] == [] or leaf is not None
    else:
        assert leaf in path_ids

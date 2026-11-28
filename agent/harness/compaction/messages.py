"""把 session 树条目转换为摘要提示可用的 app 消息。"""

from typing import Any

from ..messages import (
    create_branch_summary_message,
    create_compaction_summary_message,
    create_custom_message,
)


def get_message_from_entry(entry: Any) -> Any:
    """把 message / custom_message / branch_summary / compaction 条目转成消息。"""
    entry_type = entry["type"]
    if entry_type == "message":
        return entry["message"]
    if entry_type == "custom_message":
        return create_custom_message(
            entry["customType"],
            entry["content"],
            entry["display"],
            entry.get("details"),
            entry["timestamp"],
        )
    if entry_type == "branch_summary":
        return create_branch_summary_message(
            entry["summary"], entry["fromId"], entry["timestamp"]
        )
    if entry_type == "compaction":
        return create_compaction_summary_message(
            entry["summary"], entry["tokensBefore"], entry["timestamp"]
        )
    return None


def get_message_from_entry_for_compaction(entry: Any) -> Any:
    """compaction 自身已由摘要替代，不再作为输入消息。"""
    if entry["type"] == "compaction":
        return None
    return get_message_from_entry(entry)

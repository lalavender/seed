"""把 session 树条目转换为摘要提示可用的 app 消息。"""

from typing import Any

from ..messages import (
    create_branch_summary_message,
    create_compaction_summary_message,
    create_custom_message,
)


def get_message_from_entry(entry: Any) -> Any:
    """把 message / custom_message / branch_summary / compaction 条目转成消息。

    字段缺失或类型错误的条目返回 ``None``；这些条目来自可被手工编辑的
    会话 JSONL 文件。
    """
    if not isinstance(entry, dict):
        return None
    entry_type = entry.get("type")
    if entry_type == "message":
        message = entry.get("message")
        return message if isinstance(message, dict) else None
    if entry_type == "custom_message":
        custom_type = entry.get("customType")
        content = entry.get("content")
        display = entry.get("display")
        timestamp = entry.get("timestamp")
        if (
            not isinstance(custom_type, str)
            or not isinstance(content, (str, list))
            or not isinstance(display, bool)
            or not isinstance(timestamp, str)
        ):
            return None
        return create_custom_message(
            custom_type,
            content,
            display,
            entry.get("details"),
            timestamp,
        )
    if entry_type == "branch_summary":
        summary = entry.get("summary")
        from_id = entry.get("fromId")
        timestamp = entry.get("timestamp")
        if not all(isinstance(value, str) for value in (summary, from_id, timestamp)):
            return None
        return create_branch_summary_message(summary, from_id, timestamp)
    if entry_type == "compaction":
        summary = entry.get("summary")
        tokens_before = entry.get("tokensBefore")
        timestamp = entry.get("timestamp")
        if (
            not isinstance(summary, str)
            or not isinstance(tokens_before, int)
            or not isinstance(timestamp, str)
        ):
            return None
        return create_compaction_summary_message(summary, tokens_before, timestamp)
    return None


def get_message_from_entry_for_compaction(entry: Any) -> Any:
    """compaction 自身已由摘要替代，不再作为输入消息。"""
    if entry["type"] == "compaction":
        return None
    return get_message_from_entry(entry)

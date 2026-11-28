"""Minimal checks for coding_agent custom message constructors."""

from coding_agent.core.messages import (
    create_branch_summary_message,
    create_compaction_summary_message,
    create_custom_message,
)


def test_custom_message_uses_camel_case_type() -> None:
    msg = create_custom_message("note", "hi", True, None, "2024-01-01T00:00:00.000Z")
    assert msg["customType"] == "note"
    assert "custom_type" not in msg


def test_branch_summary_uses_camel_case_from_id() -> None:
    msg = create_branch_summary_message("s", "entry-1", "2024-01-01T00:00:00.000Z")
    assert msg["fromId"] == "entry-1"
    assert "from_id" not in msg


def test_compaction_summary_uses_camel_case_tokens_before() -> None:
    msg = create_compaction_summary_message("s", 42, "2024-01-01T00:00:00.000Z")
    assert msg["tokensBefore"] == 42
    assert "tokens_before" not in msg

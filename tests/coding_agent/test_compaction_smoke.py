"""Minimal checks for compaction cut-point logic."""

import pytest

pytest.importorskip("agent.harness.session")

from agent.harness.compaction.compaction import (
    estimate_tokens,
    find_cut_point,
    should_compact,
)


def test_compaction_estimates() -> None:
    messages = [
        {"role": "user", "content": "hello world", "timestamp": 1},
        {
            "role": "assistant",
            "content": [{"type": "text", "text": "hi there"}],
            "timestamp": 2,
        },
    ]
    assert estimate_tokens(messages[0]) == 3
    assert estimate_tokens(messages[1]) == 2
    assert should_compact(
        160, 200, {"enabled": True, "reserveTokens": 50, "keepRecentTokens": 10}
    )
    assert not should_compact(
        100, 200, {"enabled": True, "reserveTokens": 50, "keepRecentTokens": 10}
    )
    assert not should_compact(
        100, 200, {"enabled": False, "reserveTokens": 50, "keepRecentTokens": 10}
    )


def test_compaction_find_cut_point() -> None:
    entries = [
        {"type": "message", "message": {"role": "user", "content": "a" * 400}},
        {
            "type": "message",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "b" * 400}],
            },
        },
        {"type": "message", "message": {"role": "user", "content": "c" * 400}},
    ]
    result = find_cut_point(entries, 0, len(entries), 150)
    # Walking back from the newest message: 100 + 100 tokens reach the 150 budget
    # at index 1, which is the assistant half of a turn, so it is a split turn.
    assert result["firstKeptEntryIndex"] == 1
    assert result["turnStartIndex"] == 0
    assert result["isSplitTurn"] is True

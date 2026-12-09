"""压缩摘要不自行设置 maxTokens，且不把 thinking 带入摘要 prompt。"""

import asyncio

from hypothesis import given, settings
from hypothesis import strategies as st

from agent.harness.compaction.compactor import generate_summary, serialize_conversation

from .helpers import FauxModels, assistant_message, model, user_message


@settings(max_examples=20, deadline=None)
@given(
    max_tokens=st.integers(min_value=1, max_value=200_000),
    reserve_tokens=st.integers(min_value=1, max_value=50_000),
)
def test_summary_leaves_output_limit_to_provider(
    max_tokens: int, reserve_tokens: int
) -> None:
    """模型输出上限只由 provider 决定，调用方不传 maxTokens。"""
    models = FauxModels(completions=[assistant_message("summary")])
    result = asyncio.run(
        generate_summary(
            [user_message("summarize")],
            models,
            model(maxTokens=max_tokens),
            reserve_tokens,
        )
    )
    assert result["ok"] is True
    assert models.complete_calls
    assert "maxTokens" not in models.complete_calls[0]["options"]


def test_serialize_omits_thinking_blocks() -> None:
    """摘要输入只保留可见文本，不泄露 thinking。"""
    message = assistant_message(
        "visible",
        content=[
            {"type": "thinking", "thinking": "hidden reasoning"},
            {"type": "text", "text": "visible"},
        ],
    )
    serialized = serialize_conversation([message])
    assert "hidden reasoning" not in serialized
    assert "visible" in serialized

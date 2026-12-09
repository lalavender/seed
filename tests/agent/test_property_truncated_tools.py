"""截断的 assistant 消息不得执行任何工具调用。"""

import asyncio

from hypothesis import given, settings
from hypothesis import strategies as st

from agent.types import AgentToolDefinition, agent_tool_result

from .helpers import assistant_message, stream_from_message, tool_call, user_message
from .test_agent_loop import config, run_loop_to_end


@settings(max_examples=20, deadline=None)
@given(
    count=st.integers(min_value=0, max_value=3),
    stop_reason=st.sampled_from(["length", "toolUse"]),
)
def test_truncated_tool_calls_never_execute(count: int, stop_reason: str) -> None:
    """长度为 length 时全部工具调用报错；正常结束时才执行。"""
    executed: list[dict[str, object]] = []

    async def execute(tool_call_id, params, signal=None, on_update=None):
        executed.append(params)
        return agent_tool_result([{"type": "text", "text": "written"}], None)

    tool = AgentToolDefinition(name="write", execute=execute)
    context = {"systemPrompt": "", "messages": [], "tools": [tool]}
    calls = [
        tool_call(f"call-{index}", "write", {"path": f"{index}.txt"})
        for index in range(count)
    ]
    responses = [
        assistant_message("", content=calls, stop_reason=stop_reason),
        assistant_message("done"),
    ]

    async def run():
        return await run_loop_to_end(
            [user_message("run")],
            context,
            config(),
            lambda _m, _c, _o: stream_from_message(responses.pop(0)),
        )

    _events, messages = asyncio.run(run())
    results = [message for message in messages if message.get("role") == "toolResult"]
    if stop_reason == "length":
        assert executed == []
        assert len(results) == count
        for result in results:
            assert result["isError"] is True
            assert "output token limit" in result["content"][0]["text"]
    else:
        assert len(executed) == count
        assert len(results) == count
        assert all(result["isError"] is False for result in results)

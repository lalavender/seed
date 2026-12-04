"""agent 工具调用示例：faux 模型请求工具，Agent 执行后继续回答。

.venv/bin/python example/agent/02_tool_calling.py
"""

import asyncio
import time

from agent.agent import Agent
from agent.types import AgentToolDefinition, agent_tool_result
from ai.model.registry import create_models
from ai.providers.faux import faux_assistant_message, faux_provider, faux_tool_call


def now_ms() -> int:
    return int(time.time() * 1000)


async def main() -> None:
    handle = faux_provider()
    models = create_models()
    models.set_provider(handle.provider)
    model = handle.models[0]

    handle.set_responses(
        [
            faux_assistant_message(
                [faux_tool_call("get_weather", {"city": "上海"}, {"id": "call-1"})]
            ),
            faux_assistant_message("上海今天多云，22℃。"),
        ]
    )

    async def execute(tool_call_id, params, signal=None, on_update=None):
        return agent_tool_result(
            [{"type": "text", "text": "多云，22℃"}], {"city": params["city"]}
        )

    tool = AgentToolDefinition(
        name="get_weather",
        description="查询城市天气",
        parameters={
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
        label="get_weather",
        execute=execute,
    )

    agent = Agent(
        initialState={"model": model, "tools": [tool], "systemPrompt": "简洁"},
        streamFn=models.stream,
    )

    async def on_event(event, _signal=None):
        if event["type"] == "tool_execution_start":
            print(f"[tool start] {event['toolName']} {event['args']}")
        elif event["type"] == "tool_execution_end":
            print(f"[tool end] {event['result']}")
        elif event["type"] == "message_update":
            delta = event.get("assistantMessageEvent", {}).get("delta")
            if delta:
                print(delta, end="", flush=True)
        elif event["type"] == "agent_end":
            print()

    agent.subscribe(on_event)
    await agent.prompt("上海天气怎么样？")
    await agent.wait_for_idle()
    print("roles:", [m["role"] for m in agent.state.messages])


asyncio.run(main())

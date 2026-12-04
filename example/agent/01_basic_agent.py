"""agent 包基础示例：使用 faux provider 离线运行 Agent 循环。

.venv/bin/python example/agent/01_basic_agent.py
"""

import asyncio
import time

from agent.agent import Agent
from ai.model.registry import create_models
from ai.providers.faux import faux_assistant_message, faux_provider


def now_ms() -> int:
    return int(time.time() * 1000)


async def main() -> None:
    handle = faux_provider()
    models = create_models()
    models.set_provider(handle.provider)
    model = handle.models[0]

    handle.set_responses([faux_assistant_message("你好，我是 agent 示例。")])

    agent = Agent(
        initialState={"model": model, "systemPrompt": "回答简短"},
        streamFn=models.stream,
    )

    async def on_event(event, _signal=None):
        if event["type"] == "message_update":
            delta = event.get("assistantMessageEvent", {}).get("delta")
            if delta:
                print(delta, end="", flush=True)
        elif event["type"] == "agent_end":
            print()

    agent.subscribe(on_event)
    await agent.prompt("你好")
    await agent.wait_for_idle()
    print("messages:", [m["role"] for m in agent.state.messages])


asyncio.run(main())

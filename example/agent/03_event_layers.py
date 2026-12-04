"""agent 事件层示例：订阅核心循环的 AgentEvent。

运行：
  .venv/bin/python example/agent/03_event_layers.py

说明：
  - 这里订阅的是 agent 层的 AgentEvent（agent_start/turn/message/tool 生命周期）。
  - coding_agent 层的 ExtensionEvent / SessionEvent 是应用层契约，不在本示例范围；
    它们由 AgentSession 在 _emit_extension_event() 中从 AgentEvent 转译得到。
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

    handle.set_responses([faux_assistant_message("事件层示例完成。")])

    agent = Agent(
        initialState={"model": model, "systemPrompt": "回答简短"},
        streamFn=models.stream,
    )

    seen: list[str] = []

    async def on_event(event, _signal=None):
        event_type = event.get("type")
        if event_type and event_type not in seen:
            seen.append(event_type)
            print(f"[agent] {event_type}")

    agent.subscribe(on_event)
    await agent.prompt("请回复")


if __name__ == "__main__":
    asyncio.run(main())

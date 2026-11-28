"""离线演示（不需要 API key）：faux provider 返回脚本化响应，用来观察流事件协议。

.venv/bin/python example/ai/demo_faux_offline.py
"""

import asyncio
import time

from ai import create_models, faux_assistant_message, faux_provider, faux_tool_call


def now_ms() -> int:
    return int(time.time() * 1000)


async def main() -> None:
    handle = faux_provider()
    models = create_models()
    models.set_provider(handle.provider)
    model = handle.models[0]

    # 1) 文本流：逐个打印 delta，结束后从 stream.result() 取最终 AssistantMessage
    handle.set_responses(
        [faux_assistant_message("你好，我是 faux provider 的预置回复。")]
    )
    context = {
        "systemPrompt": "回答保持简短",
        "messages": [{"role": "user", "content": "你好", "timestamp": now_ms()}],
    }
    print("=== 文本流 ===")
    stream = models.stream(model, context)
    async for event in stream:
        if event["type"] == "text_delta":
            print(event["delta"], end="", flush=True)
    message = await stream.result()
    print(f"\nstopReason={message['stopReason']} usage={message['usage']}")

    # 2) 工具调用：模型要求调用 get_weather → 本地执行 → 把 toolResult 回传 → 再取最终回答
    handle.set_responses(
        [
            faux_assistant_message(
                [faux_tool_call("get_weather", {"city": "上海"}, {"id": "call-1"})]
            ),
            faux_assistant_message("上海今天多云，22℃。"),
        ]
    )
    tools = [
        {
            "name": "get_weather",
            "description": "查询城市天气",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string"}},
                "required": ["city"],
            },
        }
    ]
    messages = [
        {"role": "user", "content": "上海天气怎么样？", "timestamp": now_ms()},
    ]
    print("\n=== 工具调用 ===")
    stream = models.stream(model, {"messages": messages, "tools": tools})
    async for event in stream:
        if event["type"] == "toolcall_end":
            call = event["toolCall"]
            print(f"模型请求工具：{call['name']}({call['arguments']})")
    assistant = await stream.result()
    messages.append(assistant)  # 先放 assistant 消息，再放 toolResult
    messages.append(
        {
            "role": "toolResult",
            "toolCallId": call["id"],
            "toolName": call["name"],
            "content": [{"type": "text", "text": "多云，22℃"}],
            "isError": False,
            "timestamp": now_ms(),
        }
    )

    stream = models.stream(model, {"messages": messages, "tools": tools})
    async for event in stream:
        if event["type"] == "text_delta":
            print(event["delta"], end="", flush=True)
    final = await stream.result()
    print(f"\nstopReason={final['stopReason']}")


asyncio.run(main())

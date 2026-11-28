"""真实 provider 用法演示：环境变量鉴权 → 流式回答 → 工具调用循环。

先设置对应 provider 的环境变量（如 OPENAI_API_KEY / ANTHROPIC_API_KEY），再运行：

    .venv/bin/python example/ai/demo_chat.py
    .venv/bin/python example/ai/demo_chat.py --provider anthropic --model claude-sonnet-4-5 "上海天气怎么样？"
    .venv/bin/python example/ai/demo_chat.py --base-url http://localhost:11434/v1   # 本地兼容网关

模型来自内置目录（ai.providers.all）；自己接一个服务时用 ai.createProvider() 注册。
"""

import argparse
import asyncio
import json
import sys
import time

from ai.providers.all import builtin_models

SYSTEM_PROMPT = "你是一个简洁的中文助手；需要实时信息时调用工具。"

TOOLS = [
    {
        "name": "get_weather",
        "description": "查询城市的当前天气",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string", "description": "城市名"}},
            "required": ["city"],
        },
    }
]


def now_ms() -> int:
    return int(time.time() * 1000)


def run_tool(name: str, arguments: dict) -> str:
    """真实项目里换成真正的 API 调用；示例只做固定返回。"""
    if name == "get_weather":
        return f"{arguments.get('city', '?')}：多云，22℃"
    raise ValueError(f"未知工具：{name}")


async def main() -> int:
    parser = argparse.ArgumentParser(description="ai 包流式对话 + 工具调用示例")
    parser.add_argument("prompt", nargs="?", default="你好，请用一句话介绍你自己。")
    parser.add_argument("--provider", default="openai")
    parser.add_argument(
        "--model", default=None, help="模型 id；省略用该 provider 的第一个"
    )
    parser.add_argument(
        "--base-url", default=None, help="覆盖 baseUrl，指向本地兼容网关"
    )
    args = parser.parse_args()

    # builtinModels() = createModels() + 全部内置 provider；鉴权请求前从环境变量解析
    models = builtin_models()
    available = models.get_models(args.provider)
    if not available:
        print(f"未知 provider：{args.provider}", file=sys.stderr)
        print(
            "可选：" + ", ".join(p.id for p in models.get_providers()[:12]) + " …",
            file=sys.stderr,
        )
        return 2

    model = models.get_model(args.provider, args.model or available[0]["id"])
    if model is None:
        print(f"{args.provider} 下没有模型 {args.model}", file=sys.stderr)
        return 2
    if args.base_url:
        model = {**model, "baseUrl": args.base_url}

    auth = await models.get_auth(model)
    if auth is None:
        print(
            f"provider {args.provider} 还没有可用凭据：先设置对应环境变量"
            f"（如 OPENAI_API_KEY），或往 credential store 写入凭据。",
            file=sys.stderr,
        )
        return 1

    print(f"模型：{model['provider']}/{model['id']}\n")
    messages = [{"role": "user", "content": args.prompt, "timestamp": now_ms()}]

    for _round in range(4):  # 最多 4 轮：模型每轮可能继续请求工具
        stream = models.stream(
            model,
            {"systemPrompt": SYSTEM_PROMPT, "messages": messages, "tools": TOOLS},
        )
        async for event in stream:
            if event["type"] == "text_delta":
                print(event["delta"], end="", flush=True)
            elif event["type"] == "toolcall_end":
                call = event["toolCall"]
                print(
                    f"\n[工具调用] {call['name']} "
                    f"{json.dumps(call['arguments'], ensure_ascii=False)}"
                )
        assistant = await stream.result()
        messages.append(assistant)

        if assistant["stopReason"] == "error":
            print(f"\n请求失败：{assistant.get('errorMessage')}", file=sys.stderr)
            return 1
        if assistant["stopReason"] != "toolUse":
            print()
            break

        # 逐个执行工具，把结果作为 toolResult 消息放回上下文
        for block in assistant["content"]:
            if block["type"] != "toolCall":
                continue
            result = run_tool(block["name"], block["arguments"])
            messages.append(
                {
                    "role": "toolResult",
                    "toolCallId": block["id"],
                    "toolName": block["name"],
                    "content": [{"type": "text", "text": result}],
                    "isError": False,
                    "timestamp": now_ms(),
                }
            )
    else:
        print("\n工具轮数超过上限（4 轮）", file=sys.stderr)
        return 1

    print(f"usage：{json.dumps(assistant['usage'], ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

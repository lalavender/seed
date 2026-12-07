"""demo_magpie module."""

import asyncio
import json
import pathlib
import time

from ai import CreateProviderOptions, ProviderAuth, create_models, create_provider
from ai.api import as_streams
from ai.api.openai import completions as openai_completions

cfg = json.loads((pathlib.Path.home() / ".seed/agent/models.json").read_text())[
    "providers"
]["magpie"]

models = create_models()
models.set_provider(
    create_provider(
        CreateProviderOptions(
            id="magpie",
            name="Magpie",
            auth=ProviderAuth(),
            models=cfg["models"],
            api={"openai-completions": as_streams(openai_completions)},
        )
    )
)

base = next(m for m in cfg["models"] if m["id"] == "opendesign/deepseek-v4.1-flash-eco")
model = dict(
    base,
    provider="magpie",
    api="openai-completions",
    baseUrl=cfg["baseUrl"],  # 注意：模型里没有 baseUrl，provider 才有
    compat=cfg["compat"],
)  # provider 级 compat 要手动带上


async def main():
    stream = models.dispatch_stream_simple(
        model,
        {
            "systemPrompt": "一句话回答",
            "messages": [
                {
                    "role": "user",
                    "content": "你在哪",
                    "timestamp": int(time.time() * 1000),
                }
            ],
        },
        {
            "apiKey": cfg["apiKey"],
            "sessionId": "demo-session",  # 触发三个 session 头
            "maxTokens": 64,
        },
    )
    async for e in stream:
        if e["type"] == "text_delta":
            print(e["delta"], end="", flush=True)
    print("\nstop:", (await stream.result())["stopReason"])


asyncio.run(main())

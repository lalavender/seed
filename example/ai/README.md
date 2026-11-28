# ai 包使用示例

`ai/` 是上游 pi 的 `packages/ai` 的 Python 移植：模型目录 + 鉴权 + 流式对话 + 工具调用 +
图像生成与结构化分类。这里放可以直接运行的用法示例。

## 运行

```bash
# 离线示例：faux provider 返回脚本化响应，不需要任何 API key
.venv/bin/python example/ai/demo_faux_offline.py

# 真实 provider：先设置对应环境变量（OPENAI_API_KEY / DEEPSEEK_API_KEY / …）
.venv/bin/python example/ai/demo_chat.py
.venv/bin/python example/ai/demo_chat.py --provider deepseek --model deepseek-flash "上海天气怎么样？"
.venv/bin/python example/ai/demo_chat.py --base-url http://localhost:11434/v1   # 指向本地兼容网关
```

## 核心用法

### 1. 注册 provider，拿一个模型

```python
from ai.providers.all import builtinModels

models = builtinModels()  # createModels() + 全部内置 provider
model = models.getModel("deepseek", "deepseek-flash")
providers = models.getProviders()  # 内置 provider 列表
chat_models = models.getModels("deepseek")
```

自定义服务用 `ai.createProvider()` 造 `Provider`，再 `models.setProvider(...)`。

### 2. 流式请求（`stream` / `streamSimple`）

```python
stream = models.stream(
    model,
    {
        "systemPrompt": "回答保持简短",
        "messages": [{"role": "user", "content": "你好", "timestamp": 0}],
        "tools": [...],  # 可选
    },
)
async for event in stream:  # 事件：start/text_start/text_delta/…/done/error
    if event["type"] == "text_delta":
        print(event["delta"], end="")
message = await stream.result()  # 最终 AssistantMessage（content/usage/stopReason）
```

一次性拿整条回复用 `await models.complete(model, context)`；只调 provider 的简化参数
（`temperature`、`maxTokens`、思考档位 `reasoning` 等）用 `streamSimple` / `completeSimple`。

### 3. 鉴权

`models.stream` 请求前自动解析鉴权：优先已存凭据，否则读环境变量（各 provider 自己声明
变量名，如 `OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`DEEPSEEK_API_KEY`）。手动检查：

```python
auth = await models.getAuth(model)  # None 表示未配置
```

也可以把 key 写进凭据存储（自定义 `CredentialStore` 或 `InMemoryCredentialStore.modify(...)`，
通过 `CreateModelsOptions(credentials=...)` 注入），或在 `stream` 时直接传 `{"apiKey": ...}`。

### 4. 工具调用循环

在 `context["tools"]` 里声明 JSON Schema 工具；模型返回 `stopReason == "toolUse"` 时，
从 `assistant["content"]` 取 `type == "toolCall"` 的块，本地执行后按顺序回传
`role: "toolResult"` 消息（字段 `toolCallId` / `toolName` / `content` / `isError`），
再发下一次 `stream`。完整可运行版本见 `demo_chat.py`。

### 5. 事件协议

一条成功的流以 `start` 开始，中间是 `text_*` / `thinking_*` / `toolcall_*` 增量，
以 `done` 结束；失败以 `error` 结束，最终消息的 `stopReason` 为 `"error"`（或 `"aborted"`），
错误文本在 `errorMessage`。`done` / `error` 里都带完整 `AssistantMessage`。

### 6. 离线测试：faux provider

```python
from ai import createModels, fauxAssistantMessage, fauxProvider, fauxToolCall

handle = fauxProvider()
models = createModels()
models.setProvider(handle.provider)
handle.setResponses(
    [
        fauxAssistantMessage("hi"),
        fauxAssistantMessage([fauxToolCall("tool", {...}, {"id": "c1"})]),
    ]
)
```

`tests/ai/test_faux.py` 展示了文本、工具、usage 估算等用法。

### 7. 其他能力（按需）

- 图像生成：`await models.generateImages(image_model, {"input": [{"type": "text", "text": "…"}]})`，
  模型用 `models.getModelsOfType("image")` 找。
- 结构化分类：`await models.classify(classifier_model, {"state": {...}, "questions": {...}})`，
  模型用 `models.getModelsOfType("classifier")` 找。
- 重试 / 上下文溢出判定 / JSON 修复：`ai.utils.retry`、`ai.utils.overflow`、`ai.utils.json_parse`。

## 文件

- `demo_faux_offline.py` — 离线：文本流 + 工具调用事件（无需 key）
- `demo_chat.py` — 真实 provider：流式输出 + 工具循环 + 自定义 baseUrl

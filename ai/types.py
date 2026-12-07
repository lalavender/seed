"""ai 包的公共类型、消息、事件与 provider 契约."""

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Literal, NotRequired, Protocol, Required, TypedDict

type TelemetrySpan = Any


class DiagnosticErrorInfo(TypedDict, total=False):
    """记录在 assistant 诊断中的已脱敏错误详情."""

    name: str
    message: Required[str]
    stack: str
    code: str | int


# ---------------------------------------------------------------------------
# JSON 基础类型
# ---------------------------------------------------------------------------

type JsonValue = None | bool | int | float | str | list[JsonValue] | JsonObject
type JsonObject = dict[str, JsonValue]


class AssistantMessageDiagnostic(TypedDict, total=False):
    """已脱敏的 provider/运行时诊断，用于记录失败或恢复."""

    type: Required[str]
    timestamp: Required[int]
    error: DiagnosticErrorInfo
    details: JsonObject


type AnthropicMessagesCompat = dict[str, Any]
type BedrockCompat = dict[str, Any]
type MistralConversationsCompat = dict[str, Any]
type OpenAICompletionsCompat = dict[str, Any]
type OpenAIResponsesCompat = dict[str, Any]
type SystemOneCompat = dict[str, Any]

type ModelCompat = (
    AnthropicMessagesCompat
    | BedrockCompat
    | MistralConversationsCompat
    | OpenAICompletionsCompat
    | OpenAIResponsesCompat
)


# ---------------------------------------------------------------------------
# API 与 provider 标识符
# ---------------------------------------------------------------------------

type KnownApi = Literal[
    "openai-completions",
    "mistral-conversations",
    "openai-responses",
    "azure-openai-responses",
    "openai-codex-responses",
    "anthropic-messages",
    "bedrock-converse-stream",
    "google-generative-ai",
    "google-vertex",
    "pi-messages",
]

type Api = KnownApi | str

type KnownImageApi = Literal["openrouter-images"]

type ImageApi = KnownImageApi | str

type KnownClassifierApi = Literal[
    "typesafe-system-one",
    "cloudflare-workers-ai-system-one",
    "llama-cpp-classify",
    "openai-decisions",
]

type ClassifierApi = KnownClassifierApi | str

type KnownProvider = Literal[
    "amazon-bedrock",
    "ant-ling",
    "anthropic",
    "google",
    "google-vertex",
    "openai",
    "azure",
    "openai-codex",
    "radius",
    "typesafe",
    "nvidia",
    "deepseek",
    "github-copilot",
    "xai",
    "groq",
    "cerebras",
    "openrouter",
    "vercel-ai-gateway",
    "zai",
    "zai-coding-cn",
    "mistral",
    "minimax",
    "minimax-cn",
    "moonshotai",
    "moonshotai-cn",
    "huggingface",
    "fireworks",
    "together",
    "baseten",
    "opencode",
    "opencode-go",
    "kimi-coding",
    "meta",
    "cloudflare-workers-ai",
    "cloudflare-ai-gateway",
    "qwen-token-plan",
    "qwen-token-plan-cn",
    "qwen-token-plan-individual",
    "qwen-token-plan-individual-cn",
    "xiaomi",
    "xiaomi-token-plan-cn",
    "xiaomi-token-plan-ams",
    "xiaomi-token-plan-sgp",
]

type ProviderId = KnownProvider | str

# ---------------------------------------------------------------------------
# 采样参数
# ---------------------------------------------------------------------------

type ToolChoice = Literal["auto", "none"]
type SamplingParams = dict[str, Any]
type SamplingParamsByThinkingLevel = dict[ModelThinkingLevel, SamplingParams]


class ThinkingBudgets(TypedDict, total=False):
    """各思考档位的 token 预算（仅按 token 计费的 provider）."""

    minimal: int
    low: int
    medium: int
    high: int


# ---------------------------------------------------------------------------
# 模型定义
# ---------------------------------------------------------------------------


type ThinkingLevel = Literal["minimal", "low", "medium", "high", "xhigh", "max"]
type ModelThinkingLevel = Literal[
    "off", "minimal", "low", "medium", "high", "xhigh", "max"
]
type ModelInputModality = Literal["text", "image"]
type CacheRetention = Literal["none", "short", "long"]
type ModelPromptCacheRetention = Literal["short", "long"]


class ThinkingLevelMap(TypedDict, total=False):
    """每个 thinking 级别发送给 provider 的值。``None`` 标记该级别不受支持."""

    off: str | None
    minimal: str | None
    low: str | None
    medium: str | None
    high: str | None
    xhigh: str | None
    max: str | None


class ModelPromptCache(TypedDict, total=False):
    """short 和 long 保留层级的最佳努力 prompt 缓存生命周期（秒）."""

    short: float
    long: float


class ModelCostRates(TypedDict):
    """每百万 token 的美元成本."""

    input: float
    output: float
    cacheRead: float
    cacheWrite: float


class ModelCostTier(ModelCostRates):
    """请求级定价层级，在请求总输入超过阈值时应用."""

    inputTokensAbove: float


class ModelCost(ModelCostRates):  # noqa: D101 - TypedDict 及子类，字段名即文档
    tiers: NotRequired[list[ModelCostTier]]


class ModelImageResizeOptions(TypedDict, total=False):
    """新图片进入对话历史前应用的缓存安全缩放配置."""

    maxWidth: int
    maxHeight: int
    maxBytes: int  # base64 编码载荷的最大字节数。
    jpegQuality: int  # 1-100


class ModelImageInputLimits(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    resize: ModelImageResizeOptions
    maxPerMessage: int
    maxPerRequest: int


class ModelInputLimits(TypedDict, total=False):
    """provider 输入限制和缓存安全预处理元数据."""

    maxRequestBytes: int  # 序列化 provider 请求的最大字节数。
    images: ModelImageInputLimits


class BaseModel[TApi: str](TypedDict):
    """所有目录条目共有的字段，与条目用途无关."""

    id: str
    name: str
    api: TApi
    provider: ProviderId
    baseUrl: str
    input: list[ModelInputModality]
    inputLimits: NotRequired[ModelInputLimits]
    cost: ModelCost
    headers: NotRequired[dict[str, str]]


class Model[TApi: Api](BaseModel[TApi]):
    """Chat 模型：可用于 ``stream()`` 等接口."""

    # chat 是默认模型类型，未标 `type` 的模型即 chat 模型。
    # 对混合模型列表请用 `isModelType()` 收窄，而不是直接比较 `type`。
    type: NotRequired[Literal["chat"]]
    reasoning: bool
    # 缺失的键使用 provider 默认值；值为 None 表示该档位不受支持。
    thinkingLevelMap: NotRequired[ThinkingLevelMap]
    promptCache: NotRequired[ModelPromptCache]
    contextWindow: int
    maxTokens: int
    # 单次请求里的 `StreamOptions.samplingParams` 键会覆盖这里的值。
    samplingParams: NotRequired[SamplingParams]
    samplingParamsByThinkingLevel: NotRequired[SamplingParamsByThinkingLevel]
    # OpenAI 兼容 API 的兼容性覆盖项；缺省时按 baseUrl 自动探测。
    # TS 用条件类型按 API 收窄，Python 侧无法表达。
    compat: NotRequired[ModelCompat]


class ImageModel[TApi: ImageApi](BaseModel[TApi]):
    """图像生成模型：仅可用于 ``generateImages()``."""

    type: Literal["image"]
    # 总是包含 "image"；带 "text" 表示模型还能返回文本块。
    output: list[Literal["text", "image"]]


class ClassifierModel[TApi: ClassifierApi](BaseModel[TApi]):
    """结构化分类模型：仅可用于 ``classify()``."""

    type: Literal["classifier"]
    contextWindow: int
    # System One 类 API 的兼容性覆盖项；缺省时自动探测。
    compat: NotRequired[SystemOneCompat]


class ModelTypeMap(TypedDict):
    """各模型类型对应的模型形状."""

    chat: Model[Api]
    image: ImageModel[ImageApi]
    classifier: ClassifierModel[ClassifierApi]


type ModelType = Literal["chat", "image", "classifier"]

# provider 能列出的全部类型；用 `isModelType()` 收窄。
type AnyModel = Model[Api] | ImageModel[ImageApi] | ClassifierModel[ClassifierApi]

# ---------------------------------------------------------------------------
# Provider 请求选项
# ---------------------------------------------------------------------------

type Transport = Literal["sse", "websocket", "websocket-cached", "auto"]

# 作用域为 provider 的环境变量覆盖，优先于 os.environ。
type ProviderEnv = dict[str, str]

# 值为 None 表示屏蔽同名的 provider/API 默认请求头。
type ProviderHeaders = dict[str, str | None]


class CustomUserAgent(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    custom: str


type UserAgentMode = Literal["short", "detailed"] | CustomUserAgent


class ClientAttribution(TypedDict):
    """请求署名给谁。``getAttributionHeaders()`` 把字段映射到各 provider 的请求头."""

    # 应用名：OpenRouter 应用标题、NVIDIA invoke origin（首字母大写）、OpenCode 客户端。
    name: str
    # 应用 URL：OpenRouter `HTTP-Referer`，应用在 OpenRouter 排名中的身份，按 origin 分组。
    url: str
    # 应用类别，例如 ``["cli-agent"]``：OpenRouter `X-OpenRouter-Categories`，逗号分隔。
    categories: NotRequired[list[str]]


class ClientIdentity(TypedDict, total=False):
    """pi-ai 如何向 provider 标识调用方应用.

    每个字段都是可选的；缺失字段使用 pi-ai 默认值：带 pi-ai 版本的详细 ``User-Agent``，且不带署名请求头。纯 JSON，因此可以持久化。
    """

    # 默认值："detailed"。
    userAgent: UserAgentMode
    # Provider 署名请求头。缺失或 None：不添加；None 也会关闭
    # 合并身份设置的署名。
    attribution: ClientAttribution | None
    # detailed `User-Agent` 中的版本。默认：pi-ai 版本。
    version: str


type FetchFunction = Callable[..., Any]

type AbortSignal = Any


class ProviderResponse(TypedDict):
    """provider 请求返回的 HTTP 状态与响应头."""

    status: int
    headers: dict[str, str]


class ProviderRequestOptions[TModel = Model[Api]](TypedDict):
    """provider 请求共享的鉴权、HTTP 传输与生命周期回调."""

    signal: NotRequired[AbortSignal]
    # 本次逻辑请求所产生的遥测数据所用的父 span（显式指定）。
    telemetry: NotRequired[TelemetrySpan]
    apiKey: NotRequired[str]
    # 用于 provider HTTP 请求的 fetch 实现，默认取运行时的全局 fetch。
    # 不影响 WebSocket 传输。
    fetch: NotRequired[FetchFunction]
    # provider 级环境变量，优先于 os.environ。
    env: NotRequired[ProviderEnv]
    # 在发送前查看或替换 provider 载荷；返回 None 表示保持原载荷不变。
    onPayload: NotRequired[Callable[[Any, TModel], Any]]
    # HTTP 响应到达后调用。
    onResponse: NotRequired[Callable[[ProviderResponse, TModel], Any]]
    # 自定义 HTTP 请求头，与 provider 默认头合并，调用方优先。
    # 在 AWS Bedrock 上这些头在 SigV4 签名之前注入，因此保留头
    # （x-amz-*、authorization、host）会被忽略，以保证 SigV4/bearer 鉴权有效。
    headers: NotRequired[ProviderHeaders]
    # 请求如何标识调用方应用：User-Agent 与 provider 归因请求头。
    identity: NotRequired[ClientIdentity]
    # HTTP 请求超时（毫秒），仅对支持该参数的 provider/SDK 生效。
    timeoutMs: NotRequired[int]
    # 客户端重试的最大次数，仅对支持客户端重试的 provider/SDK 生效。
    maxRetries: NotRequired[int]
    # 服务端要求长时间等待时，单次重试等待的上限（毫秒）。
    # 默认 60000；设为 0 表示不设上限。
    maxRetryDelayMs: NotRequired[int]


class StreamOptions(ProviderRequestOptions[Model[Api]]):
    """``stream()`` 的选项."""

    # HTTP 响应到达后、响应体流被消费之前调用。
    onResponse: NotRequired[Callable[[ProviderResponse, Model[Api]], Any]]
    # 在 Seed 归一化之前观察每个解析出的 provider 流事件。
    # 事件数据归适配器所有，须视为只读；不支持的适配器不会调用它。
    onProviderStreamEvent: NotRequired[Callable[[Any, Model[Api]], Any]]
    temperature: NotRequired[float]
    # 任意采样参数，按原样合并进请求体，位置在具名请求字段之后，
    # 因此这里的键会覆盖它们。按 key 覆盖 `Model.samplingParams`。
    # 仅 OpenAI 兼容适配器会应用。
    samplingParams: NotRequired[SamplingParams]
    maxTokens: NotRequired[int]
    # 支持多种传输方式的 provider 首选哪种传输方式。
    transport: NotRequired[Transport]
    # prompt 缓存保留偏好。默认 "short"。
    cacheRetention: NotRequired[CacheRetention]
    # 可选的会话标识，供支持按会话缓存的 provider 使用
    # （prompt 缓存、请求路由等）。
    sessionId: NotRequired[str]
    # 本次请求不使用、也不记录服务端延续状态
    # （例如 Anthropic 的消息线程）。用于缓存预热等重放场景。
    disableContinuation: NotRequired[bool]
    # WebSocket 建连超时（仅握手阶段，毫秒）；连上之后的流空闲
    # 由 timeoutMs 控制。
    websocketConnectTimeoutMs: NotRequired[int]
    # API 请求的可选元数据。provider 只取自己认识的字段，其余忽略
    # （例如 Anthropic 的 `user_id`）。
    metadata: NotRequired[dict[str, Any]]


type ProviderStreamOptions = StreamOptions


class DeferredFetchOptions(ProviderRequestOptions[Model[Api]]):
    # provider 长轮询的最长时间（毫秒）。默认 0，表示只做一次状态检查。
    """轮询延迟 provider 响应所用的选项."""

    wait: NotRequired[int]


# 尽力取消延迟响应用的请求选项。
type DeferredCancelOptions = ProviderRequestOptions[Model[Api]]

# 每个 API 的选项类型定义在各 API 实现模块里，尚未移植，
# 因此此处保持不透明。将来替换为从 ai/api/* 导入。
type AnthropicOptions = dict[str, Any]  # 实现见 api/anthropic/
type AzureOpenAIResponsesOptions = dict[
    str, Any
]  # 实现见 api/openai/azure_responses.py
type BedrockOptions = dict[str, Any]  # 实现见 api/bedrock/converse_stream.py
type GoogleOptions = dict[str, Any]  # 实现见 api/google/generative_ai.py
type GoogleVertexOptions = dict[str, Any]  # 实现见 api/google/vertex.py
type MistralOptions = dict[str, Any]  # 实现见 api/mistral/conversations.py
type OpenAICodexResponsesOptions = dict[
    str, Any
]  # 实现见 api/openai/codex_responses.py
type OpenAICompletionsOptions = dict[str, Any]  # 实现见 api/openai/completions.py
type OpenAIResponsesOptions = dict[str, Any]  # 实现见 api/openai/responses.py
type PiMessagesOptions = dict[str, Any]  # 实现见 api/messages.py


# 把已知 API 映射到各自完整的 provider 选项类型。
# 用函数式语法以保留带连字符的 API 标识符。
ApiOptionsMap = TypedDict(
    "ApiOptionsMap",
    {
        "anthropic-messages": AnthropicOptions,
        "openai-completions": OpenAICompletionsOptions,
        "openai-responses": OpenAIResponsesOptions,
        "openai-codex-responses": OpenAICodexResponsesOptions,
        "azure-openai-responses": AzureOpenAIResponsesOptions,
        "google-generative-ai": GoogleOptions,
        "google-vertex": GoogleVertexOptions,
        "mistral-conversations": MistralOptions,
        "bedrock-converse-stream": BedrockOptions,
        "pi-messages": PiMessagesOptions,
    },
)


type ApiStreamOptions[TApi: Api] = StreamOptions


class DeferredWindow(TypedDict, total=False):
    """支持延迟响应的 provider 所接受的轮询窗口."""

    window: Literal["15m", "1h", "24h"]


class SimpleStreamOptions(StreamOptions):
    """统一选项，其中推理参数交给 ``streamSimple()`` / ``completeSimple()``."""

    # 简单请求用的 provider 无关工具选择。省略时由适配器按 provider 决定。
    toolChoice: NotRequired[ToolChoice]
    reasoning: NotRequired[ThinkingLevel]
    # 请求有能力的 provider 返回可长期保存的句柄，并异步继续该请求。
    deferred: NotRequired[bool | DeferredWindow]
    # 各思考档位的自定义 token 预算（仅按 token 计费的 provider）。
    thinkingBudgets: NotRequired[ThinkingBudgets]


class ClassifierOptions(ProviderRequestOptions[ClassifierModel[ClassifierApi]]):
    # 在归一化为概率之前，把答案 logits 除以该值：大于 1 使分布更平缓，
    # 小于 1 使其更尖锐。必须为正数。无法应用该参数的 API 会忽略它。
    """结构化分类请求的选项."""

    temperature: NotRequired[float]


class ImagesOptions(ProviderRequestOptions[ImageModel[ImageApi]]):
    # API 请求的可选元数据；provider 只取自己认识的字段。
    """图像生成请求的选项."""

    metadata: NotRequired[dict[str, Any]]


# TS 中为 `ImagesOptions & Record<string, unknown>`。
type ProviderImagesOptions = ImagesOptions


# ---------------------------------------------------------------------------
# Provider 流接口
# ---------------------------------------------------------------------------


class AssistantMessageEventStream(Protocol):
    """可异步迭代的 ``AssistantMessageEvent`` 流，最终给出结果."""

    def __aiter__(self) -> AsyncIterator[AssistantMessageEvent]:
        """返回遍历流事件的异步迭代器."""
        ...

    async def result(self) -> AssistantMessage:
        """等待并返回最终的 assistant 消息."""
        ...


class ProviderStreams(Protocol):
    """API 实现模块统一的流契约.

    ``ai/api/`` 下的每个模块都导出 ``stream`` 和 ``streamSimple``；
    具备能力的模块还可能导出延迟响应的两个方法，但它们无法用 Protocol
    的可选成员表达，因此没有在此声明：
    ``fetchDeferred(model, handle, options=None) -> AssistantMessageEventStream``
    和 ``cancelDeferred(model, handle, options=None) -> None``。
    """

    def stream(
        self,
        model: Model[Api],
        context: TranscriptContext,
        options: StreamOptions | None = None,
    ) -> AssistantMessageEventStream:
        """以完整选项启动流式请求."""
        ...

    def stream_simple(
        self,
        model: Model[Api],
        context: TranscriptContext,
        options: SimpleStreamOptions | None = None,
    ) -> AssistantMessageEventStream:
        """以与 provider 无关的推理选项启动流式请求."""
        ...


class ProviderImages(Protocol):
    """图像生成 API 模块统一的契约.

    ``ai/api/`` 下每个图像 API 模块都只导出 ``generateImages``，
    因此模块本身即满足该接口。
    """

    def generate_images(
        self,
        model: ImageModel[ImageApi],
        context: ImagesContext,
        options: ImagesOptions | None = None,
    ) -> Awaitable[AssistantImages]:
        """为一次请求生成图像."""
        ...


class ProviderClassifier(Protocol):
    """分类器 API 模块所实现的统一契约."""

    def classify(
        self,
        model: ClassifierModel[ClassifierApi],
        context: ClassifierContext,
        options: ClassifierOptions | None = None,
    ) -> Awaitable[ClassifierResult]:
        """把一次请求分类为结构化答案."""
        ...


class StreamFunction[TApi: Api = Api, TOptions: StreamOptions = StreamOptions](
    Protocol
):
    """带类型化选项的通用 stream 函数.

    契约：

    * 接收已归一化的转录：system prompt 和工具都放在开头的 system
      消息里，绝不放 context 本身。
    * 必须返回 ``AssistantMessageEventStream``。
    * 直接调用 ``streamSimple()`` 时，缺少请求鉴权可以同步抛出异常。
      一旦返回了流，请求/模型/运行时错误都应编码进该流。
    * 错误终止必须产出一个 ``stopReason`` 为 "error" 或 "aborted"、
      并带 ``errorMessage`` 的 ``AssistantMessage``，通过流协议发出。
    """

    def __call__(
        self,
        model: Model[TApi],
        context: TranscriptContext,
        options: TOptions | None = None,
    ) -> AssistantMessageEventStream:
        """为该模型启动流式请求."""
        ...


class ImagesFunction[TOptions: ImagesOptions = ImagesOptions](Protocol):
    """图像 API 模块导出的图像生成入口."""

    def __call__(
        self,
        model: ImageModel[ImageApi],
        context: ImagesContext,
        options: TOptions | None = None,
    ) -> Awaitable[AssistantImages]:
        """为该模型生成图像."""
        ...


class ClassifierFunction[TOptions: ClassifierOptions = ClassifierOptions](Protocol):
    """分类 API 模块导出的分类入口."""

    def __call__(
        self,
        model: ClassifierModel[ClassifierApi],
        context: ClassifierContext,
        options: TOptions | None = None,
    ) -> Awaitable[ClassifierResult]:
        """为该模型分类输入."""
        ...


# ---------------------------------------------------------------------------
# 消息内容
# ---------------------------------------------------------------------------


class TextSignatureV1(TypedDict):
    """附加在文本内容上的 provider 签名元数据."""

    v: Literal[1]
    id: str
    phase: NotRequired[Literal["commentary", "final_answer"]]


class TextContent(TypedDict):
    """assistant 文本内容块."""

    type: Literal["text"]
    text: str
    # 例如 OpenAI responses 的消息元数据（旧式 id 字符串或 TextSignatureV1 JSON）。
    textSignature: NotRequired[str]


class ThinkingContent(TypedDict):
    """assistant 推理/思考内容块."""

    type: Literal["thinking"]
    thinking: str
    # provider 私有的、不透明或已序列化的推理重放数据。
    thinkingSignature: NotRequired[str]
    # 为 true 表示思考内容被安全过滤掉了；不透明的加密载荷存于
    # `thinkingSignature`，以便回传给 API 维持多轮连续性。
    redacted: NotRequired[bool]


class ImageContent(TypedDict):
    """base64 编码的图片内容块."""

    type: Literal["image"]
    data: str  # base64 编码的图片数据
    mimeType: str  # 例如 "image/jpeg"、"image/png"


class ToolCall(TypedDict):
    """模型请求的工具调用."""

    type: Literal["toolCall"]
    id: str
    name: str
    arguments: JsonObject
    thoughtSignature: NotRequired[str]  # Google 专用：用于复用思考上下文的不透明签名。
    namespace: NotRequired[
        str
    ]  # OpenAI Responses 的命名空间，用于调用动态加载或带命名空间的工具。
    # 当模型返回的完整 arguments 文本不是合法 JSON 对象时设置；
    # 此时 `arguments` 为 `{}`。这里描述问题并包含模型返回的原文；
    # 工具参数校验会带着该信息失败。
    argumentsError: NotRequired[str]


class Cost(TypedDict):
    """一次请求的费用明细."""

    input: float  # 目录推导的输入成本。
    output: float  # 目录推导的输出成本。
    cacheRead: float  # 目录推导的缓存读取成本。
    cacheWrite: float  # 目录推导的缓存写入成本。
    # 可得的最佳总额：provider 支持时用其结算成本，否则用目录估算值。
    total: float
    # `total` 为 provider 结算成本时为 true；为目录估算值时 false；
    # 缺省也视为 false。
    totalFromProvider: NotRequired[bool]


class Usage(TypedDict):
    """provider 上报的 token 用量与费用."""

    input: int
    output: int
    cacheRead: int
    cacheWrite: int
    # `cacheWrite` 中按 1 小时保留写入的部分。仅 Anthropic 会区分此项。
    cacheWrite1h: NotRequired[int]
    # provider 上报的推理/思考 token 数。它是 `output` 的子集：
    # `output` 已包含这些 token。
    reasoning: NotRequired[int]
    totalTokens: int
    cost: Cost


type StopReason = Literal[
    "pending", "stop", "length", "toolUse", "error", "aborted", "deferred"
]


def empty_cost() -> Cost:
    """一个新的零值 ``Cost``（pi-ai 的 ``EMPTY_USAGE.cost`` 字面量）."""
    return {
        "input": 0.0,
        "output": 0.0,
        "cacheRead": 0.0,
        "cacheWrite": 0.0,
        "total": 0.0,
    }


def empty_usage() -> Usage:
    """一个新的零值 ``Usage``（pi-ai 的 ``EMPTY_USAGE`` 字面量）."""
    return {
        "input": 0,
        "output": 0,
        "cacheRead": 0,
        "cacheWrite": 0,
        "totalTokens": 0,
        "cost": empty_cost(),
    }


class DeferredHandle(TypedDict):
    """用于恢复延迟响应的 provider 句柄."""

    provider: str
    modelId: str
    api: str
    # provider 侧的凭据，例如响应 id，或批处理 id 加行 id。
    id: str
    expiresAt: NotRequired[int]
    pollAfterMs: NotRequired[int]
    # 重建最终 assistant 消息所需的 provider 转换数据。
    data: NotRequired[JsonValue]


# ---------------------------------------------------------------------------
# 消息
# ---------------------------------------------------------------------------


class SystemMessage(TypedDict):
    """系统指令与工具声明.

    开头的 system 消息即 system prompt。其后的 system 消息则修改它：
    ``content`` 添加从该点起的指令，``sections`` 替换或删除具名 prompt
    分节，``toolsAdded``/``toolsRemoved`` 改变工具集合。按顺序重放所有
    system 消息即可得到当前的 prompt 与工具集合。
    """

    role: Literal["system"]
    # 指令文本。位于首条消息时是基础 prompt；之后的则是追加指令。
    content: str | list[TextContent]
    # 按名字有序的 prompt 分节，原样渲染在 `content` 之后。
    # 首条消息负责声明这些分节；后续消息按名字替换，None 表示删除某节。
    # 每节都应自定界（一个标签或标题），以便模型把更新与原文对应起来。
    # 避免用纯数字式的名字；JSON 对象会重排这类键。
    sections: NotRequired[dict[str, str | None]]
    # 从此刻起可用的工具完整定义。
    toolsAdded: NotRequired[list[Tool]]
    # 从此刻起不再可用的工具。
    toolsRemoved: NotRequired[list[ToolReference]]
    timestamp: int  # Unix 时间戳，单位毫秒


class UserMessage(TypedDict):
    """请求中的用户消息."""

    role: Literal["user"]
    content: str | list[TextContent | ImageContent]
    timestamp: int  # Unix 时间戳，单位毫秒


class AssistantMessage(TypedDict):
    """assistant 响应，包含内容、用量和停止原因."""

    role: Literal["assistant"]
    content: list[TextContent | ThinkingContent | ToolCall]
    api: Api
    provider: ProviderId
    model: str
    # provider 上报的实际模型；可能与请求的 `model` 相同。
    responseModel: NotRequired[str]
    # provider 私有的响应/消息标识，在上游 API 提供时才有。
    responseId: NotRequired[str]
    # 本次响应实际使用的 provider 原生 effort 档位。
    # 历史消息或不受管的响应缺省。
    providerThinkingLevel: NotRequired[str]
    # 本次响应中 agent 循环请求的 Seed 思考档位。
    # 在 agent 循环之外以及历史响应中缺省。
    thinkingLevel: NotRequired[ModelThinkingLevel]
    # 已脱敏的 provider/运行时诊断，记录失败与恢复。
    diagnostics: NotRequired[list[AssistantMessageDiagnostic]]
    usage: Usage
    stopReason: StopReason
    deferred: NotRequired[DeferredHandle]
    errorMessage: NotRequired[str]
    rawStopReason: NotRequired[str]
    # provider 对「模型是否显式结束本轮」的指示。
    # 仅为调试保留，不影响 agent 控制流。
    endTurn: NotRequired[bool]
    timestamp: int  # 请求开始时的 Unix 时间戳，单位毫秒。
    # 从 `timestamp` 到响应结束的毫秒数，用单调时钟测得。
    # 仅当流看到该响应开始时的最后一条消息才设置；历史消息以及
    # 事后拉取的延迟结果缺省。
    durationMs: NotRequired[int]


class NestedToolCallRecord(TypedDict):
    """某个工具在其运行期间发起的工具调用，例如来自 codemode 脚本."""

    id: str
    name: str
    # 超过大小上限时省略；此时 `argumentsBytes` 给出其大小。
    arguments: NotRequired[JsonObject]
    # arguments 以 JSON 计（UTF-8）的字节数，在 `arguments` 被省略时设置。
    argumentsBytes: NotRequired[int]
    # "unfinished"：调用方工具结束时该调用仍在运行。
    status: Literal["ok", "error", "unfinished"]
    durationMs: NotRequired[int]
    # 错误文本，已截断。
    error: NotRequired[str]


class NestedToolCalls(TypedDict):
    """工具发起的嵌套调用的受限记录；结果不记录."""

    calls: list[NestedToolCallRecord]
    # 有调用被丢弃、参数被省略或有调用未结束时为 false。
    complete: bool


class ToolResultMessage[TDetails = JsonValue](TypedDict):
    """工具调用返回的结果."""

    role: Literal["toolResult"]
    toolCallId: str
    toolName: str
    content: list[TextContent | ImageContent]  # 支持文本和图片。
    details: NotRequired[TDetails]
    usage: NotRequired[
        Usage
    ]  # 工具自身执行产生的 usage（如有），不计入主 LLM 上下文计费。
    nestedCalls: NotRequired[
        NestedToolCalls
    ]  # 该工具调用过的其他工具。仅保留在会话记录里，不发给模型。
    isError: bool
    timestamp: int  # 结果创建时的 Unix 时间戳，单位毫秒。
    durationMs: NotRequired[int]  # 工具执行的毫秒耗时，用单调时钟测得。


type Message = SystemMessage | UserMessage | AssistantMessage | ToolResultMessage


# ---------------------------------------------------------------------------
# 图像生成
# ---------------------------------------------------------------------------

type ImagesInputContent = TextContent | ImageContent
type ImagesOutputContent = TextContent | ImageContent


class ImagesContext(TypedDict):
    """图像生成 API 接受的输入."""

    input: list[ImagesInputContent]


type ImagesStopReason = Literal["stop", "error", "aborted"]


class AssistantImages(TypedDict):
    """图像生成响应."""

    api: ImageApi
    provider: ProviderId
    model: str
    output: list[ImagesOutputContent]
    responseId: NotRequired[str]
    usage: NotRequired[Usage]
    stopReason: ImagesStopReason
    errorMessage: NotRequired[str]
    timestamp: int  # Unix 时间戳，单位毫秒


# ---------------------------------------------------------------------------
# 结构化分类
# ---------------------------------------------------------------------------


class ClassifierChoiceQuestion(TypedDict):
    """带命名选项的分类问题."""

    type: Literal["choice"]
    instructions: str
    criteria: dict[str, str]


class ClassifierScoreQuestion(TypedDict):
    """按命名标准打分的分类问题."""

    type: Literal["score"]
    instructions: str
    criteria: list[str]


# 键是字面量字符串 "true" 与 "false"。
ClassifierBoolCriteria = TypedDict(  # noqa: UP013 - "true"/"false" 不是合法标识符
    "ClassifierBoolCriteria", {"true": str, "false": str}
)


class ClassifierBoolQuestion(TypedDict):
    """带 true/false 标准的分类问题."""

    type: Literal["bool"]
    instructions: str
    criteria: ClassifierBoolCriteria


type ClassifierQuestion = (
    ClassifierChoiceQuestion | ClassifierScoreQuestion | ClassifierBoolQuestion
)


class ClassifierContext(TypedDict):
    """传给分类器的输入与问题."""

    state: JsonObject
    # 与 `state` 一起判定的图片。只有 `input` 含 "image" 的模型接受；
    # 其他模型会返回错误结果。
    images: NotRequired[list[ImageContent]]
    questions: dict[str, ClassifierQuestion]


class ClassifierChoiceAnswer(TypedDict):
    """针对命名选项的分类答案."""

    type: Literal["choice"]
    choice: str
    probabilities: dict[str, float]
    confidence: float


class ClassifierScoreAnswer(TypedDict):
    """带数值分数的分类答案."""

    type: Literal["score"]
    score: float
    confidence: float


class ClassifierBoolAnswer(TypedDict):
    """true/false 问题的分类答案."""

    type: Literal["bool"]
    probability: float


type ClassifierAnswer = (
    ClassifierChoiceAnswer | ClassifierScoreAnswer | ClassifierBoolAnswer
)
type ClassifierStopReason = Literal["stop", "error", "aborted"]


class ClassifierResult(TypedDict):
    """结构化分类响应."""

    api: ClassifierApi
    provider: ProviderId
    model: str
    answers: dict[str, ClassifierAnswer]
    usage: NotRequired[Usage]
    stopReason: ClassifierStopReason
    errorMessage: NotRequired[str]
    timestamp: int  # Unix 时间戳，单位毫秒


# ---------------------------------------------------------------------------
# 工具与请求上下文
# ---------------------------------------------------------------------------

# OpenAI 受限采样所用的语法变体。
type GrammarFormat = Literal["openai_lark", "openai_regex"]

type GrammarVariants = dict[GrammarFormat, str]  # 部分：每个键都是可选的


class ConstrainedSamplingJsonSchema(TypedDict):
    """JSON Schema 受限采样的偏好设置."""

    type: Literal["json_schema"]
    strict: Literal["prefer", "require"]


class ConstrainedSamplingGrammar(TypedDict):
    """按 provider 提供的语法约束采样变体."""

    type: Literal["grammar"]
    variants: GrammarVariants


# 工具可选的 provider 侧受限采样配置。
#
# `json_schema` 大致对应那些把它实现为 json-schema 受限采样的 API 里的
# `strict` 概念。语法变体让调用方为同一种目标语言提供 provider 专属编码。
type ConstrainedSamplingConfig = (
    ConstrainedSamplingJsonSchema | ConstrainedSamplingGrammar
)


class Tool[TParameters: object = object](TypedDict):
    """模型可调用的工具.

    ``parameters`` 是其参数的 JSON Schema：schema builder 的输出、
    TypeBox schema，或任意 JSON Schema 对象。
    """

    name: str
    description: str
    parameters: TParameters
    constrainedSampling: NotRequired[Literal[False] | ConstrainedSamplingConfig]


class ToolReference(TypedDict):
    """按名称引用工具."""

    name: str


class Context(TypedDict):
    """公开 stream 入口接受的请求输入.

    ``systemPrompt`` 与 ``tools`` 是开头 system 消息的简写；
    ``normalizeContext()`` 会在请求到达 provider 之前把它们折叠进去。
    """

    systemPrompt: NotRequired[str]
    messages: list[Message]
    tools: NotRequired[list[Tool]]


class TranscriptContext(TypedDict):
    """传给 provider 与 API 实现模块的已归一化请求上下文."""

    messages: list[Message]


# ---------------------------------------------------------------------------
# Assistant 消息事件协议
# ---------------------------------------------------------------------------


class AssistantMessageStartEvent(TypedDict):
    """assistant 响应开始时发出的事件."""

    type: Literal["start"]
    partial: AssistantMessage


class TextStartEvent(TypedDict):
    """文本块开始时发出的事件."""

    type: Literal["text_start"]
    contentIndex: int
    partial: AssistantMessage


class TextDeltaEvent(TypedDict):
    """携带文本增量的事件."""

    type: Literal["text_delta"]
    contentIndex: int
    delta: str
    partial: AssistantMessage


class TextEndEvent(TypedDict):
    """文本块结束时发出的事件."""

    type: Literal["text_end"]
    contentIndex: int
    content: str
    partial: AssistantMessage


class ThinkingStartEvent(TypedDict):
    """思考块开始时发出的事件."""

    type: Literal["thinking_start"]
    contentIndex: int
    partial: AssistantMessage


class ThinkingDeltaEvent(TypedDict):
    """携带思考增量的事件."""

    type: Literal["thinking_delta"]
    contentIndex: int
    delta: str
    partial: AssistantMessage


class ThinkingEndEvent(TypedDict):
    """思考块结束时发出的事件."""

    type: Literal["thinking_end"]
    contentIndex: int
    content: str
    partial: AssistantMessage


class ToolCallStartEvent(TypedDict):
    """工具调用开始时发出的事件."""

    type: Literal["tool_call_start"]
    contentIndex: int
    partial: AssistantMessage


class ToolCallDeltaEvent(TypedDict):
    """携带工具调用参数增量的事件."""

    type: Literal["tool_call_delta"]
    contentIndex: int
    delta: str
    partial: AssistantMessage


class ToolCallEndEvent(TypedDict):
    """工具调用完成时发出的事件."""

    type: Literal["tool_call_end"]
    contentIndex: int
    toolCall: ToolCall
    partial: AssistantMessage


class AssistantMessageDoneEvent(TypedDict):
    """携带最终 assistant 消息的事件."""

    type: Literal["done"]
    reason: Literal["stop", "length", "toolUse", "deferred"]
    message: AssistantMessage


class AssistantMessageErrorEvent(TypedDict):
    """携带终止错误的事件."""

    type: Literal["error"]
    reason: Literal["aborted", "error"]
    error: AssistantMessage


type AssistantMessageEvent = (
    AssistantMessageStartEvent
    | TextStartEvent
    | TextDeltaEvent
    | TextEndEvent
    | ThinkingStartEvent
    | ThinkingDeltaEvent
    | ThinkingEndEvent
    | ToolCallStartEvent
    | ToolCallDeltaEvent
    | ToolCallEndEvent
    | AssistantMessageDoneEvent
    | AssistantMessageErrorEvent
)

# AssistantMessageEventStream 的事件协议。
#
# 成功的流先发 `start`，随后是增量更新，以 `done` 结束。若在开始生成之前
# 请求建立就失败，流也可以直接以 `error` 结束；`start` 之后的失败同样以
# `error` 结束。直接调用 `streamSimple()` 时，缺少请求鉴权会同步抛出异常。
# 更新与 `done` 绝不能出现在 `start` 之前。
#
# `partial` 是共享的「目前已收到的响应」实时对象，而非某个事件时刻的快照。
# 文本块与思考块在其 `*_start` 事件发出时是空的，只通过对应的 `*_delta`
# 事件增长，直到权威的 `*_end`。被脱敏的思考内容可能在 start 时已完整，
# 不再产生 delta。`toolcall_start` 时的工具调用参数由 provider 决定，
# 后续 JSON 更新由 `toolcall_delta` 携带。

"""agent 循环与 harness 共用的类型定义。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, NotRequired, Protocol, Required, TypedDict

from ai.types import (
    AssistantMessage,
    AssistantMessageEvent,
    Context,
    ImageContent,
    Model,
    ModelThinkingLevel,
    SimpleStreamOptions,
    SystemMessage,
    TextContent,
    ToolCall,
    ToolResultMessage,
    UserMessage,
    empty_usage,
)

from .utils import now_ms

StreamFn = Callable[[Model, Context, "SimpleStreamOptions | None"], Any]
"""agent 循环使用的 stream 函数（``Models.stream_simple`` 满足该契约）。

契约：
- 对请求、模型或运行时失败不得抛异常或 reject。
- 必须返回 ``AssistantMessageEventStream``（或可 await 出它的对象）。
- 失败须通过协议事件编码进返回的流，并以一条 stopReason 为 "error" 或
  "aborted"、带 errorMessage 的 ``AssistantMessage`` 结尾。
"""

ToolExecutionMode = Literal["sequential", "parallel"]
QueueMode = Literal["all", "one-at-a-time"]

AgentToolCall = ToolCall


class BeforeToolCallResult(TypedDict, total=False):
    block: bool
    reason: str


class AfterToolCallResult(TypedDict, total=False):
    content: list[TextContent | ImageContent]
    details: Any
    isError: bool
    terminate: bool


class BeforeToolCallContext(TypedDict, total=False):
    assistantMessage: AssistantMessage
    toolCall: AgentToolCall
    args: Any
    context: AgentContext


class AfterToolCallContext(TypedDict, total=False):
    assistantMessage: AssistantMessage
    toolCall: AgentToolCall
    args: Any
    result: AgentToolResult
    isError: bool
    context: AgentContext


class ShouldStopAfterTurnContext(TypedDict, total=False):
    message: AssistantMessage
    toolResults: list[ToolResultMessage]
    context: AgentContext
    newMessages: list[AgentMessage]


class AgentLoopTurnUpdate(TypedDict, total=False):
    context: AgentContext
    model: Model
    thinkingLevel: ThinkingLevel


PrepareNextTurnContext = ShouldStopAfterTurnContext


class AgentLoopConfig(SimpleStreamOptions, total=False):
    """低层 agent 循环的配置；未给出的可选键不生效。

    可调用字段显式允许 ``None``，循环用 ``config.get(...)`` 判断是否存在。
    """

    model: Required[Model]
    convertToLlm: Required[Callable[[list[AgentMessage]], Any]]
    transformContext: Callable[..., Awaitable[list[AgentMessage]]] | None
    getApiKey: Callable[[str], Any] | None
    shouldStopAfterTurn: Callable[[ShouldStopAfterTurnContext], Any] | None
    prepareNextTurn: Callable[[PrepareNextTurnContext], Any] | None
    getSteeringMessages: Callable[[], Awaitable[list[AgentMessage]]] | None
    getFollowUpMessages: Callable[[], Awaitable[list[AgentMessage]]] | None
    toolExecution: ToolExecutionMode
    beforeToolCall: Callable[..., Awaitable[BeforeToolCallResult | None]] | None
    afterToolCall: Callable[..., Awaitable[AfterToolCallResult | None]] | None


ThinkingLevel = ModelThinkingLevel


class CustomAgentMessages(Protocol):
    """应用自定义消息的可扩展基类。

    源码接口为空，应用通过声明合并来扩展它；在 Python 里，应用可继承该
    protocol 声明自己的消息形状，并用 ``AgentMessage | MyMessage`` 拓宽
    :data:`AgentMessage`。
    """


# ---------------------------------------------------------------------------
# app 消息——``AgentMessage`` 联合类型中不发给 LLM 的那一半
#
# 每条消息都带 ``Literal`` 的 ``role`` 标签，因此 ``match`` 分派即可收窄联合
# 类型（无需 isinstance）。源码视为可选的字段声明为 ``NotRequired``，而不是
# 把整条记录标成 ``total=False``——后者会让判别用的标签也变成可选。
# ---------------------------------------------------------------------------


class BashExecutionMessage(TypedDict):
    """``!`` shell 逃逸的记录，会作为 user 文本回放进上下文。"""

    role: Literal["bashExecution"]
    command: str
    output: str
    cancelled: bool
    exitCode: NotRequired[int | None]
    truncated: NotRequired[bool]
    fullOutputPath: NotRequired[str]
    timestamp: NotRequired[int]
    # 为 true 时该消息保留在会话记录里，但绝不会发给上游。
    excludeFromContext: NotRequired[bool]


class CustomMessage(TypedDict):
    """扩展通过 ``send_message()`` 注入的消息。"""

    role: Literal["custom"]
    customType: str
    content: str | list[TextContent | ImageContent]
    display: bool
    details: NotRequired[Any]
    timestamp: NotRequired[int]


class BranchSummaryMessage(TypedDict):
    """记录会话从另一个分支返回的标记。"""

    role: Literal["branchSummary"]
    summary: str
    fromId: str
    timestamp: int


class CompactionSummaryMessage(TypedDict):
    """保存替代已压缩历史的摘要的标记。"""

    role: Literal["compactionSummary"]
    summary: str
    tokensBefore: int
    timestamp: int


type AgentMessage = (
    SystemMessage
    | UserMessage
    | AssistantMessage
    | ToolResultMessage
    | BashExecutionMessage
    | CustomMessage
    | BranchSummaryMessage
    | CompactionSummaryMessage
)
"""LLM 消息与应用消息的联合类型（``Message | CustomAgentMessages[...]``）。

以 ``role`` 判别。消费方应使用 ``match message["role"]`` 收窄，而不是退回到
``dict[str, Any]``。
"""


class AgentToolResult(TypedDict, total=False):
    content: Required[list[TextContent | ImageContent]]
    details: Any
    terminate: bool


AgentToolUpdateCallback = Callable[[AgentToolResult], Any]


class AgentTool(Protocol):
    """agent 运行时使用的工具定义。"""

    name: str
    description: str
    parameters: dict[str, Any]
    label: str

    def execute(
        self,
        tool_call_id: str,
        params: Any,
        signal: Any = None,
        on_update: AgentToolUpdateCallback | None = None,
    ) -> Awaitable[AgentToolResult]: ...


async def _unimplemented_execute(*_args: Any, **_kwargs: Any) -> AgentToolResult:
    raise NotImplementedError("AgentTool.execute is not implemented")


@dataclass
class AgentToolDefinition:
    """``AgentTool`` 的具体实现。

    ``execute`` 是异步可调用对象 ``(tool_call_id, params, signal, on_update)``；
    未实现时抛出 :class:`NotImplementedError`。
    """

    name: str
    description: str = ""
    parameters: dict[str, Any] = field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )
    label: str = ""
    execute: Callable[..., Awaitable[AgentToolResult]] = _unimplemented_execute
    prepare_arguments: Callable[[Any], Any] | None = None
    execution_mode: ToolExecutionMode | None = None


class AgentContext(TypedDict):
    """传入低层 agent 循环的上下文快照。"""

    systemPrompt: NotRequired[str]
    messages: list[AgentMessage]
    tools: NotRequired[list[AgentTool]]


# ---------------------------------------------------------------------------
# 事件——由 agent 循环流出，以 ``type`` 判别
# ---------------------------------------------------------------------------


class AgentStartEvent(TypedDict):
    type: Literal["agent_start"]


class AgentEndEvent(TypedDict):
    type: Literal["agent_end"]
    messages: list[AgentMessage]


class TurnStartEvent(TypedDict):
    type: Literal["turn_start"]


class TurnEndEvent(TypedDict):
    type: Literal["turn_end"]
    message: AgentMessage
    toolResults: list[ToolResultMessage]


class MessageStartEvent(TypedDict):
    type: Literal["message_start"]
    message: AgentMessage


class MessageUpdateEvent(TypedDict):
    type: Literal["message_update"]
    message: AgentMessage
    assistantMessageEvent: AssistantMessageEvent


class MessageEndEvent(TypedDict):
    type: Literal["message_end"]
    message: AgentMessage


class ToolExecutionStartEvent(TypedDict):
    type: Literal["tool_execution_start"]
    toolCallId: str
    toolName: str
    args: Any


class ToolExecutionUpdateEvent(TypedDict):
    type: Literal["tool_execution_update"]
    toolCallId: str
    toolName: str
    args: Any
    partialResult: AgentToolResult


class ToolExecutionEndEvent(TypedDict):
    type: Literal["tool_execution_end"]
    toolCallId: str
    toolName: str
    result: AgentToolResult
    isError: bool


type AgentEvent = (
    AgentStartEvent
    | AgentEndEvent
    | TurnStartEvent
    | TurnEndEvent
    | MessageStartEvent
    | MessageUpdateEvent
    | MessageEndEvent
    | ToolExecutionStartEvent
    | ToolExecutionUpdateEvent
    | ToolExecutionEndEvent
)


"""agent 生命周期
  - ``{"type": "agent_start"}``
  - ``{"type": "agent_end", "messages": [...]}``
回合（turn）生命周期
  - ``{"type": "turn_start"}``
  - ``{"type": "turn_end", "message": ..., "toolResults": [...]}``
消息生命周期
  - ``{"type": "message_start", "message": ...}``
  - ``{"type": "message_update", "message": ..., "assistantMessageEvent": ...}``
  - ``{"type": "message_end", "message": ...}``
工具执行生命周期
  - ``{"type": "tool_execution_start", "toolCallId", "toolName", "args"}``
  - ``{"type": "tool_execution_update", ..., "partialResult"}``
  - ``{"type": "tool_execution_end", ..., "result", "isError"}``

事件以普通 ``dict`` 传递；``AgentEvent`` 是给 ``emit`` 接收方与订阅方
做静态类型检查用的视图。
"""


class AgentState:
    """agent 的公开状态。
    ``tools`` 与 ``messages`` 走访问器属性，实现方可以在保存前复制传入的数组。
    """

    def __init__(
        self,
        system_prompt: str = "",
        model: Model | None = None,
        thinking_level: ThinkingLevel = "off",
        tools: list[AgentTool] | None = None,
        messages: list[AgentMessage] | None = None,
    ) -> None:
        self.system_prompt = system_prompt
        self.model = model
        self.thinking_level = thinking_level
        self._tools = list(tools or [])
        self._messages = list(messages or [])
        self.is_streaming = False
        self.streaming_message: AgentMessage | None = None
        self.pending_tool_calls: set[str] = set()
        self.error_message: str | None = None

    @property
    def tools(self) -> list[AgentTool]:
        return self._tools

    @tools.setter
    def tools(self, next_tools: list[AgentTool]) -> None:
        self._tools = list(next_tools)

    @property
    def messages(self) -> list[AgentMessage]:
        return self._messages

    @messages.setter
    def messages(self, next_messages: list[AgentMessage]) -> None:
        self._messages = list(next_messages)


def create_failure_message(model: Model, error: Any, aborted: bool) -> AssistantMessage:
    """把一次运行失败编码为 assistant 错误消息。"""
    return {
        "role": "assistant",
        "content": [{"type": "text", "text": ""}],
        "api": model["api"],
        "provider": model["provider"],
        "model": model["id"],
        "usage": empty_usage(),
        "stopReason": "aborted" if aborted else "error",
        "errorMessage": str(error),
        "timestamp": now_ms(),
    }


def agent_tool_result(
    content: list[TextContent | ImageContent] | None = None,
    details: Any = None,
    terminate: bool | None = None,
) -> AgentToolResult:
    """构造一个 ``AgentToolResult`` 字面量。"""
    result: AgentToolResult = {
        "content": list(content or []),
        "details": {} if details is None else details,
    }
    if terminate is not None:
        result["terminate"] = terminate
    return result


def text_result(
    text: str, details: Any = None, terminate: bool | None = None
) -> AgentToolResult:
    """便捷函数：只有文本的工具结果。"""
    return agent_tool_result([{"type": "text", "text": text}], details, terminate)

"""RPC 模式的命令、响应与类型定义。"""

from typing import Any, Literal, NotRequired, TypedDict

from agent.harness.session import SessionModel, SessionStatus
from agent.types import ThinkingLevel
from ai.types import ImageContent, Model

from ...core.workspace import SourceInfo

QueueMode = Literal["all", "one-at-a-time"]


class RpcPromptCommand(TypedDict, total=False):
    """发送提示词的 RPC 命令。"""

    id: str
    type: Literal["prompt"]
    message: str
    images: list[ImageContent]
    streamingBehavior: Literal["steer", "followUp"]


class RpcSteerCommand(TypedDict, total=False):
    """流式期间插入的 steer 命令。"""

    id: str
    type: Literal["steer"]
    message: str
    images: list[ImageContent]


class RpcFollowUpCommand(TypedDict, total=False):
    """等待当前轮次结束后发送的 follow-up 命令。"""

    id: str
    type: Literal["follow_up"]
    message: str
    images: list[ImageContent]


class RpcGetSessionMessagesCommand(TypedDict, total=False):
    """读取后代会话消息的 RPC 命令。"""

    id: str
    type: Literal["get_session_messages"]
    sessionPath: str


class RpcCommandBase(TypedDict, total=False):
    """Simple commands sharing only ``id`` and ``type``."""

    id: str
    type: str


type RpcCommand = (
    RpcPromptCommand
    | RpcSteerCommand
    | RpcFollowUpCommand
    | RpcGetSessionMessagesCommand
    | RpcCommandBase
    | dict[str, Any]
)


class RpcSlashCommand(TypedDict, total=False):
    """RPC 可用的 slash command 信息。"""

    name: str
    description: str
    source: Literal["extension", "prompt", "skill"]
    sourceInfo: SourceInfo


class RpcSessionState(TypedDict, total=False):
    """RPC 客户端可见的会话状态快照。"""

    model: Model
    thinkingLevel: ThinkingLevel
    isStreaming: bool
    isCompacting: bool
    steeringMode: QueueMode
    followUpMode: QueueMode
    sessionFile: str
    sessionId: str
    sessionName: str
    autoCompactionEnabled: bool
    messageCount: int
    pendingMessageCount: int


class RpcResponse(TypedDict, total=False):
    """对 RPC 命令的响应。"""

    id: str
    type: Literal["response"]
    command: str
    success: bool
    data: Any
    error: str


class RpcExtensionUIRequest(TypedDict, total=False):
    """扩展发起的 UI 请求。"""

    type: Literal["extension_ui_request"]
    id: str
    method: str
    # customEvent 事件：扩展自定义类型与结构化负载。
    customType: str
    payload: dict[str, Any]
    title: str
    message: str
    options: list[str]
    timeout: int
    placeholder: str
    prefill: str
    notifyType: Literal["info", "warning", "error"]
    statusKey: str
    statusText: str
    widgetKey: str
    widgetLines: list[str]
    widgetPlacement: Literal["aboveEditor", "belowEditor"]
    text: str


class RpcExtensionUIResponse(TypedDict, total=False):
    """客户端对扩展 UI 请求的响应。"""

    type: Literal["extension_ui_response"]
    id: str
    value: str
    confirmed: bool
    cancelled: bool


type RpcCommandType = str


class RpcHelloData(TypedDict):
    """``hello`` 的自描述数据。"""

    protocolVersion: int
    version: str
    commands: list[str]


class RpcSessionEntry(TypedDict):
    """``list_sessions`` 返回的单条会话元数据。"""

    path: str
    id: str
    cwd: str
    created: str
    modified: str
    messageCount: int
    # 由最后一条 assistant 的 stopReason 推断；没有 assistant 时为 failed。
    status: SessionStatus
    name: NotRequired[str]
    parentSessionPath: NotRequired[str]
    parentSessionKind: NotRequired[str]
    firstMessage: NotRequired[str]
    model: NotRequired[SessionModel]


class RpcListSessionsData(TypedDict):
    """``list_sessions`` 的响应数据。"""

    sessions: list[RpcSessionEntry]


class RpcSessionMessagesData(TypedDict):
    """``get_session_messages`` 的响应数据；消息形状与 ``get_messages`` 相同。"""

    messages: list[Any]
    name: str


class RpcAuthProvider(TypedDict):
    """单个 provider 的认证状态。"""

    id: str
    name: str
    configured: bool
    source: NotRequired[str]
    label: NotRequired[str]


class RpcAuthStatusData(TypedDict):
    """``get_auth_status`` 的响应数据。"""

    providers: list[RpcAuthProvider]


class RpcTrustData(TypedDict):
    """``get_trust`` / ``set_trust`` 的响应数据。"""

    path: str
    trusted: bool | None

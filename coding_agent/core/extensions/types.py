"""扩展系统类型。

扩展可以：

- 订阅 agent 生命周期事件
- 注册 LLM 可调用的工具
- 注册命令、键盘快捷键和 CLI 标志
- 通过 UI 原语与用户交互

数据形状统一用 ``TypedDict``（事件、结果、选项），行为接口用 ``Protocol``。
``ToolDefinition`` 也是 ``TypedDict``，运行时就是普通 dict，字段一律用下标访问。
"""

from collections.abc import Awaitable, Callable
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    NotRequired,
    Protocol,
    Required,
    TypedDict,
    TypeGuard,
    cast,
)

from agent.harness.compaction import CompactionPreparation, CompactionResult
from agent.harness.session import (
    BranchSummaryEntry,
    CompactionEntry,
    ReadonlySessionManager,
    SessionEntry,
    SessionManager,
)
from agent.types import AgentToolResult, AgentToolUpdateCallback, ToolExecutionMode

from ..event_bus import EventBus
from ..exec import ExecOptions, ExecResult
from ..keybindings import AppKeybinding, KeybindingsManager
from ..messages import CustomMessage
from ..slash_commands import SlashCommandInfo
from ..source_info import SourceInfo
from ..system_prompt import BuildSystemPromptOptions

if TYPE_CHECKING:
    from agent.types import AgentMessage, ThinkingLevel
    from ai.types import (
        Api,
        AssistantMessageEvent,
        ImageContent,
        Model,
        ModelInputModality,
        TextContent,
        ToolResultMessage,
    )
    from coding_agent.core.bash_executor import BashResult
    from coding_agent.core.model_registry import ModelRegistry
    from coding_agent.core.tools.bash import (
        BashOperations,
        BashToolDetails,
        BashToolInput,
    )
    from coding_agent.core.tools.edit import EditToolDetails, EditToolInput
    from coding_agent.core.tools.find import FindToolDetails, FindToolInput
    from coding_agent.core.tools.grep import GrepToolDetails, GrepToolInput
    from coding_agent.core.tools.ls import LsToolDetails, LsToolInput
    from coding_agent.core.tools.read import ReadToolDetails, ReadToolInput
    from coding_agent.core.tools.write import WriteToolInput
    from coding_agent.modes.interactive.theme.theme import Theme
    from ui.tui import (
        TUI,
        AutocompleteProvider,
        Component,
        EditorComponent,
        EditorTheme,
    )

__all__ = [
    "AfterProviderResponseEvent",
    "AgentEndEvent",
    "AgentStartEvent",
    "AgentToolResult",
    "AgentToolUpdateCallback",
    "AppKeybinding",
    "AppendEntryHandler",
    "AutocompleteProviderFactory",
    "BashToolCallEvent",
    "BashToolResultEvent",
    "BeforeAgentStartEvent",
    "BeforeAgentStartEventResult",
    "BeforeProviderRequestEvent",
    "BeforeProviderRequestEventResult",
    "BuildSystemPromptOptions",
    "CompactOptions",
    "ContextEvent",
    "ContextEventResult",
    "ContextUsage",
    "CustomToolCallEvent",
    "CustomToolResultEvent",
    "EditToolCallEvent",
    "EditToolResultEvent",
    "EditorFactory",
    "ExecOptions",
    "ExecResult",
    "Extension",
    "ExtensionAPI",
    "ExtensionActions",
    "ExtensionCommandContext",
    "ExtensionCommandContextActions",
    "ExtensionContext",
    "ExtensionContextActions",
    "ExtensionError",
    "ExtensionEvent",
    "ExtensionFactory",
    "ExtensionFlag",
    "ExtensionHandler",
    "ExtensionMode",
    "ExtensionRuntime",
    "ExtensionShortcut",
    "ExtensionUIContext",
    "ExtensionUIDialogOptions",
    "ExtensionWidgetOptions",
    "FindToolCallEvent",
    "FindToolResultEvent",
    "GetActiveToolsHandler",
    "GetAllToolsHandler",
    "GetCommandsHandler",
    "GetThinkingLevelHandler",
    "GrepToolCallEvent",
    "GrepToolResultEvent",
    "InputEvent",
    "InputEventResult",
    "InputSource",
    "KeybindingsManager",
    "LoadExtensionsResult",
    "LsToolCallEvent",
    "LsToolResultEvent",
    "MessageEndEvent",
    "MessageRenderOptions",
    "MessageRenderer",
    "MessageStartEvent",
    "MessageUpdateEvent",
    "ModelSelectEvent",
    "ModelSelectSource",
    "ProjectTrustContext",
    "ProjectTrustEvent",
    "ProjectTrustEventDecision",
    "ProjectTrustEventResult",
    "ProjectTrustHandler",
    "ProviderConfig",
    "ProviderModelConfig",
    "ReadToolCallEvent",
    "ReadToolResultEvent",
    "RegisteredCommand",
    "RegisteredTool",
    "ReplacedSessionContext",
    "ResolvedCommand",
    "ResourcesDiscoverEvent",
    "ResourcesDiscoverResult",
    "SendMessageHandler",
    "SendUserMessageHandler",
    "SessionBeforeCompactEvent",
    "SessionBeforeCompactResult",
    "SessionBeforeForkEvent",
    "SessionBeforeForkResult",
    "SessionBeforeSwitchEvent",
    "SessionBeforeSwitchResult",
    "SessionBeforeTreeEvent",
    "SessionBeforeTreeResult",
    "SessionCompactEvent",
    "SessionEvent",
    "SessionShutdownEvent",
    "SessionStartEvent",
    "SessionTreeEvent",
    "SetActiveToolsHandler",
    "SetLabelHandler",
    "SetModelHandler",
    "SetThinkingLevelHandler",
    "TerminalInputHandler",
    "ToolCallEvent",
    "ToolCallEventResult",
    "ToolDefinition",
    "ToolExecutionEndEvent",
    "ToolExecutionMode",
    "ToolExecutionStartEvent",
    "ToolExecutionUpdateEvent",
    "ToolInfo",
    "ToolRenderResultOptions",
    "ToolResultEvent",
    "ToolResultEventResult",
    "TreePreparation",
    "TurnEndEvent",
    "TurnStartEvent",
    "UserBashEvent",
    "UserBashEventResult",
    "WidgetPlacement",
    "WorkingIndicatorOptions",
    "WriteToolCallEvent",
    "WriteToolResultEvent",
    "defineTool",
    "isBashToolResult",
    "isEditToolResult",
    "isFindToolResult",
    "isGrepToolResult",
    "isLsToolResult",
    "isReadToolResult",
    "isToolCallEventType",
    "isWriteToolResult",
]

# ============================================================================
# UI 上下文
# ============================================================================


class ExtensionUIDialogOptions(TypedDict, total=False):
    """扩展 UI 对话框的选项。"""

    signal: Any
    """用于以编程方式关闭对话框的 AbortSignal。"""

    timeout: int
    """超时时间（毫秒）。对话框自动关闭并显示实时倒计时。"""


WidgetPlacement = Literal["aboveEditor", "belowEditor"]
"""扩展小组件的放置位置。"""


class ExtensionWidgetOptions(TypedDict, total=False):
    """扩展小组件的选项。"""

    placement: WidgetPlacement
    """小组件渲染的位置。默认为 "aboveEditor"。"""


TerminalInputHandler = Callable[[str], "dict[str, Any] | None"]
"""扩展的原始终端输入监听器。"""


class WorkingIndicatorOptions(TypedDict, total=False):
    """交互式流式加载器的工作指示器配置。"""

    frames: list[str]
    """动画帧。使用空数组可完全隐藏指示器。自定义帧会原样渲染。"""

    intervalMs: int
    """动画指示器的帧间隔（毫秒）。"""


AutocompleteProviderFactory = Callable[["AutocompleteProvider"], "AutocompleteProvider"]
"""在当前自动补全提供者之上包装额外行为。"""

EditorFactory = Callable[["TUI", "EditorTheme", KeybindingsManager], "EditorComponent"]


class ExtensionUIContext(Protocol):
    """扩展请求交互式 UI 的 UI 上下文。

    每种模式（交互式、RPC、打印）提供各自的实现。
    """

    async def select(
        self,
        title: str,
        options: list[str],
        opts: ExtensionUIDialogOptions | None = None,
    ) -> str | None:
        """显示选择器并返回用户的选择。"""
        ...

    async def confirm(
        self, title: str, message: str, opts: ExtensionUIDialogOptions | None = None
    ) -> bool:
        """显示确认对话框。"""
        ...

    async def input(
        self,
        title: str,
        placeholder: str | None = None,
        opts: ExtensionUIDialogOptions | None = None,
    ) -> str | None:
        """显示文本输入对话框。"""
        ...

    def notify(self, message: str, type: str | None = None) -> None:
        """向用户显示通知（``"info" | "warning" | "error"``）。"""
        ...

    def onTerminalInput(self, handler: TerminalInputHandler) -> Callable[[], None]:  # noqa: N802 - 扩展 API/协议名
        """监听原始终端输入（仅交互模式）。返回取消订阅函数。"""
        ...

    def setStatus(self, key: str, text: str | None) -> None:  # noqa: N802 - 扩展 API/协议名
        """在页脚/状态栏设置状态文本。传入 None 可清除。"""
        ...

    def setWorkingMessage(self, message: str | None = None) -> None:  # noqa: N802 - 扩展 API/协议名
        """设置流式传输期间显示的工作/加载消息。不传参数可恢复默认。"""
        ...

    def setWorkingVisible(self, visible: bool) -> None:  # noqa: N802 - 扩展 API/协议名
        """在流式传输期间显示或隐藏内置的交互式工作加载器行。"""
        ...

    def setWorkingIndicator(  # noqa: N802 - 扩展 API/协议名
        self, options: WorkingIndicatorOptions | None = None
    ) -> None:
        """配置流式传输期间显示的交互式工作指示器。"""
        ...

    def setHiddenThinkingLabel(self, label: str | None = None) -> None:  # noqa: N802 - 扩展 API/协议名
        """设置隐藏思考块显示的标签。不传参数可恢复默认。"""
        ...

    def setWidget(  # noqa: N802 - 扩展 API/协议名
        self, key: str, content: Any, options: ExtensionWidgetOptions | None = None
    ) -> None:
        """设置在编辑器上方或下方显示的小组件。

        接受字符串数组或组件工厂
        ``(tui, theme) -> Component``。
        """
        ...

    def setFooter(self, factory: Any) -> None:  # noqa: N802 - 扩展 API/协议名
        """设置自定义页脚组件，或传入 None 恢复内置页脚。"""
        ...

    def setHeader(self, factory: Any) -> None:  # noqa: N802 - 扩展 API/协议名
        """设置自定义页眉组件（启动时显示在聊天上方），或传入 None 恢复内置页眉。"""
        ...

    def set_title(self, title: str) -> None:
        """设置终端窗口/标签页标题。"""
        ...

    async def custom(self, factory: Any, options: dict[str, Any] | None = None) -> Any:
        """显示具有键盘焦点的自定义组件。"""
        ...

    def pasteToEditor(self, text: str) -> None:  # noqa: N802 - 扩展 API/协议名
        """将文本粘贴到编辑器，触发粘贴处理（大内容会折叠）。"""
        ...

    def setEditorText(self, text: str) -> None:  # noqa: N802 - 扩展 API/协议名
        """设置核心输入编辑器中的文本。"""
        ...

    def getEditorText(self) -> str:  # noqa: N802 - 扩展 API/协议名
        """从核心输入编辑器获取当前文本。"""
        ...

    async def editor(self, title: str, prefill: str | None = None) -> str | None:
        """显示多行编辑器用于文本编辑。"""
        ...

    def addAutocompleteProvider(self, factory: AutocompleteProviderFactory) -> None:  # noqa: N802 - 扩展 API/协议名
        """在内置提供者之上堆叠额外的自动补全行为。"""
        ...

    def setEditorComponent(self, factory: EditorFactory | None) -> None:  # noqa: N802 - 扩展 API/协议名
        """通过工厂函数设置自定义编辑器组件。传入 None 恢复默认编辑器。"""
        ...

    def getEditorComponent(self) -> EditorFactory | None:  # noqa: N802 - 扩展 API/协议名
        """获取当前配置的自定义编辑器工厂；使用默认编辑器时为 None。"""
        ...

    @property
    def theme(self) -> Theme:
        """获取当前主题用于样式设置。"""
        ...

    def getAllThemes(self) -> list[dict[str, str | None]]:  # noqa: N802 - 扩展 API/协议名
        """获取所有可用主题及其名称和文件路径。"""
        ...

    def getTheme(self, name: str) -> Theme | None:  # noqa: N802 - 扩展 API/协议名
        """按名称加载主题但不切换到它。未找到时返回 None。"""
        ...

    def set_theme(self, theme: str | Theme) -> dict[str, Any]:  # noqa: N802 - 扩展 API/协议名
        """按名称或 Theme 对象设置当前主题（``{"success": ..., "error"?: ...}``）。"""
        ...

    def getToolsExpanded(self) -> bool:  # noqa: N802 - 扩展 API/协议名
        """获取当前工具输出展开状态。"""
        ...

    def setToolsExpanded(self, expanded: bool) -> None:  # noqa: N802 - 扩展 API/协议名
        """设置工具输出展开状态。"""
        ...


# ============================================================================
# 扩展上下文
# ============================================================================


class ContextUsage(TypedDict):
    tokens: int | None
    """估算的上下文 token 数；未知时为 None（例如压缩后、下一次 LLM 响应前）。"""

    contextWindow: int
    """模型的上下文窗口大小（token 数）。"""

    percent: float | None
    """上下文使用量占上下文窗口的百分比；tokens 未知时为 None。"""


class CompactOptions(TypedDict, total=False):
    customInstructions: str
    onComplete: Callable[[CompactionResult], None]
    on_error: Callable[[Exception], None]


ExtensionMode = Literal["tui", "rpc", "json", "print"]
"""扩展宿主的当前运行模式。"""


class ExtensionContext(Protocol):
    """传递给扩展事件处理器的上下文。"""

    @property
    def ui(self) -> ExtensionUIContext:
        """用于用户交互的 UI 方法。"""
        ...

    @property
    def mode(self) -> ExtensionMode:
        """当前运行模式。使用 "tui" 来防护仅终端的 UI，如自定义组件。"""
        ...

    @property
    def hasUI(self) -> bool:  # noqa: N802 - 扩展 API/协议名
        """是否可用支持对话框的 UI（TUI 和 RPC 模式为 true）。"""
        ...

    @property
    def cwd(self) -> str:
        """当前工作目录。"""
        ...

    @property
    def sessionManager(self) -> ReadonlySessionManager:  # noqa: N802 - 扩展 API/协议名
        """会话管理器（只读）。"""
        ...

    @property
    def modelRegistry(self) -> ModelRegistry:  # noqa: N802 - 扩展 API/协议名
        """用于 API 密钥解析的模型注册表。"""
        ...

    @property
    def model(self) -> Model[Any] | None:
        """当前模型（可能为 None）。"""
        ...

    def isIdle(self) -> bool:  # noqa: N802 - 扩展 API/协议名
        """agent 是否空闲（未流式传输）。"""
        ...

    def isProjectTrusted(self) -> bool:  # noqa: N802 - 扩展 API/协议名
        """该项目上下文是否启用了项目本地信任。"""
        ...

    @property
    def signal(self) -> Any | None:
        """当前中止信号；agent 未流式传输时为 None。"""
        ...

    def abort(self) -> None:
        """中止当前 agent 操作。"""
        ...

    def hasPendingMessages(self) -> bool:  # noqa: N802 - 扩展 API/协议名
        """是否有排队等待的消息。"""
        ...

    def shutdown(self) -> None:
        """优雅关闭 seed 并退出。所有上下文可用。"""
        ...

    def getContextUsage(self) -> ContextUsage | None:  # noqa: N802 - 扩展 API/协议名
        """获取当前活动模型的上下文使用量。"""
        ...

    def compact(self, options: CompactOptions | None = None) -> None:
        """触发压缩，不等待完成。"""
        ...

    def getSystemPrompt(self) -> str:  # noqa: N802 - 扩展 API/协议名
        """获取当前生效的系统提示。"""
        ...


class ExtensionCommandContext(ExtensionContext, Protocol):
    """命令处理器的扩展上下文。

    包含仅在用户发起的命令中才安全的会话控制方法。
    """

    def getSystemPromptOptions(self) -> BuildSystemPromptOptions:  # noqa: N802 - 扩展 API/协议名
        """获取当前基础系统提示构造选项。"""
        ...

    async def waitForIdle(self) -> None:  # noqa: N802 - 扩展 API/协议名
        """等待 agent 完成流式传输。"""
        ...

    async def newSession(  # noqa: N802 - 扩展 API/协议名
        self, options: NewSessionHandlerOptions | None = None
    ) -> dict[str, bool]:
        """开始新会话，可选初始化。"""
        ...

    async def fork(
        self,
        entryId: str,  # noqa: N803 - 扩展 API/协议名
        options: ForkHandlerOptions | None = None,  # noqa: N803 - 扩展 API/协议名
    ) -> dict[str, bool]:
        """从指定条目分叉，创建新会话文件。"""
        ...

    async def navigateTree(  # noqa: N802 - 扩展 API/协议名
        self,
        targetId: str,  # noqa: N803 - 扩展 API/协议名
        options: NavigateTreeOptions | None = None,  # noqa: N803 - 扩展 API/协议名
    ) -> dict[str, bool]:
        """导航到会话树中的不同位置。"""
        ...

    async def switchSession(  # noqa: N802 - 扩展 API/协议名
        self,
        sessionPath: str,  # noqa: N803 - 扩展 API/协议名
        options: SwitchSessionOptions | None = None,  # noqa: N803 - 扩展 API/协议名
    ) -> dict[str, bool]:
        """切换到不同的会话文件。"""
        ...

    async def reload(self) -> None:
        """重新加载扩展、技能、提示和主题。"""
        ...


class ReplacedSessionContext(ExtensionCommandContext, Protocol):
    """会话切换后绑定到替换会话的新命令上下文。

    在 ``newSession()``、``fork()`` 和
    ``switchSession()`` 的 ``withSession()`` 回调中传入。
    """

    async def sendMessage(  # noqa: N802 - 扩展 API/协议名
        self, message: CustomMessage, options: SendMessageOptions | None = None
    ) -> None:
        """向会话发送自定义消息。"""
        ...

    async def sendUserMessage(  # noqa: N802 - 扩展 API/协议名
        self, content: Any, options: SendUserMessageOptions | None = None
    ) -> None:
        """向 agent 发送用户消息。"""
        ...


class SendMessageOptions(TypedDict, total=False):
    triggerTurn: bool
    deliverAs: Literal["steer", "followUp", "nextTurn"]


class SendUserMessageOptions(TypedDict, total=False):
    deliverAs: Literal["steer", "followUp"]


# ============================================================================
# 工具类型
# ============================================================================


class ToolRenderResultOptions(TypedDict):
    """工具结果的渲染选项。"""

    expanded: bool
    """结果视图是否展开。"""

    isPartial: bool
    """是否为部分/流式结果。"""


class ToolRenderContext(TypedDict, total=False):
    """传递给工具渲染器的上下文。"""

    args: Any
    """当前工具调用参数。同一工具调用的调用/结果渲染共享。"""

    toolCallId: str
    """本次工具执行的唯一 id。同一工具调用的调用/结果渲染保持稳定。"""

    invalidate: Callable[[], None]
    """使该工具执行组件失效以重绘。"""

    lastComponent: Any
    """该渲染槽位之前返回的组件（如果有）。"""

    state: Any
    """该工具行的共享渲染器状态。由 tool_execution.py 初始化。"""

    cwd: str
    """本次工具执行的工作目录。"""

    executionStarted: bool
    """工具执行是否已开始。"""

    argsComplete: bool
    """工具调用参数是否完整。"""

    isPartial: bool
    """工具结果是否为部分/流式。"""

    expanded: bool
    """结果视图是否展开。"""

    showImages: bool
    """TUI 中当前是否显示内联图片。"""

    isError: bool
    """当前结果是否为错误。"""


class ToolDefinition(TypedDict, total=False):
    """``registerTool()`` 使用的工具定义（运行时是普通 dict）。

    ``parameters`` 是 JSON Schema 字典（上游为 TypeBox ``TSchema``）。
    """

    name: str
    """工具名称（用于 LLM 工具调用）。"""

    label: str
    """UI 中的人类可读标签。"""

    description: str
    """给 LLM 的描述。"""

    promptSnippet: str | None
    """可选的一行摘要，用于默认系统提示的 Available tools 部分。"""

    promptGuidelines: list[str] | None
    """可选的指南要点，追加到默认系统提示的 Guidelines 部分。"""

    parameters: Any
    """参数模式（JSON Schema）。"""

    renderShell: str | None
    """``"default" | "self"`` - ToolExecutionComponent 是否渲染标准彩色外壳。"""

    prepareArguments: Callable[[Any], Any] | None
    """兼容层，在 schema 验证前准备原始工具调用参数。"""

    executionMode: ToolExecutionMode | None
    """每工具执行模式覆盖（``"sequential"`` / ``"parallel"``）。"""

    execute: Callable[..., Awaitable[Any]]
    """执行工具：``execute(toolCallId, params, signal, onUpdate, ctx)``。"""

    renderCall: Callable[..., Any] | None
    """工具调用显示的自定义渲染：``renderCall(args, theme, context)``。"""

    renderResult: Callable[..., Any] | None
    """工具结果显示的自定义渲染：``renderResult(result, options, theme, context)``。"""


def defineTool(tool: ToolDefinition | dict[str, Any]) -> ToolDefinition:  # noqa: N802 - 扩展 API/协议名
    """保留独立工具定义的参数推断。

    在将工具赋值给变量或通过数组
    （如 ``customTools``）传递时使用。
    """
    return cast("ToolDefinition", tool)


# ============================================================================
# 启动/资源事件
# ============================================================================


class ProjectTrustEvent(TypedDict):
    type: Literal["project_trust"]
    cwd: str


ProjectTrustEventDecision = Literal["yes", "no", "undecided"]


class ProjectTrustEventResult(TypedDict, total=False):
    trusted: ProjectTrustEventDecision
    remember: bool


class ProjectTrustContext(TypedDict, total=False):
    cwd: str
    mode: ExtensionMode
    hasUI: bool
    ui: Any
    """``Pick<ExtensionUIContext, "select" | "confirm" | "input" | "notify">``。"""


ProjectTrustHandler = Callable[[ProjectTrustEvent, ProjectTrustContext], Any]
"""``(event, ctx) -> ProjectTrustEventResult | Awaitable[ProjectTrustEventResult]``。"""


class ResourcesDiscoverEvent(TypedDict):
    """session_start 之后触发，允许扩展提供额外的资源路径。"""

    type: Literal["resources_discover"]
    cwd: str
    reason: Literal["startup", "reload"]


class ResourcesDiscoverResult(TypedDict, total=False):
    """resources_discover 事件处理器的结果。"""

    skillPaths: list[str]
    promptPaths: list[str]
    themePaths: list[str]


# ============================================================================
# 会话事件
# ============================================================================


class SessionStartEvent(TypedDict):
    """会话启动、加载或重新加载时触发。"""

    type: Literal["session_start"]
    reason: Literal["startup", "reload", "new", "resume", "fork"]
    """此次会话启动发生的原因。"""

    previousSessionFile: NotRequired[str | None]
    """之前活动的会话文件。对 "new"、"resume" 和 "fork" 存在。"""


class SessionBeforeSwitchEvent(TypedDict, total=False):
    """切换到另一个会话前触发（可取消）。"""

    type: Literal["session_before_switch"]
    reason: Literal["new", "resume"]
    targetSessionFile: str | None


class SessionBeforeForkEvent(TypedDict, total=False):
    """分叉会话前触发（可取消）。"""

    type: Literal["session_before_fork"]
    entryId: str
    position: Literal["before", "at"]


class SessionBeforeCompactEvent(TypedDict, total=False):
    """上下文压缩前触发（可取消或自定义）。"""

    type: Literal["session_before_compact"]
    preparation: CompactionPreparation
    branchEntries: list[SessionEntry]
    customInstructions: str | None
    reason: Literal["manual", "threshold", "overflow"]
    """触发压缩的原因：手动 /compact、上下文阈值或上下文溢出恢复。"""

    willRetry: bool
    """压缩后中止的轮次是否重试（溢出恢复）。"""

    signal: Any


class SessionCompactEvent(TypedDict, total=False):
    """上下文压缩后触发。"""

    type: Literal["session_compact"]
    compactionEntry: CompactionEntry
    fromExtension: bool
    reason: Literal["manual", "threshold", "overflow"]
    """触发压缩的原因：手动 /compact、上下文阈值或上下文溢出恢复。"""

    willRetry: bool
    """压缩后中止的轮次是否重试（溢出恢复）。"""


class SessionShutdownEvent(TypedDict, total=False):
    """因退出、重新加载或会话替换而拆卸扩展运行时前触发。"""

    type: Literal["session_shutdown"]
    reason: Literal["quit", "reload", "new", "resume", "fork"]
    targetSessionFile: str | None
    """因会话替换而关闭时的目标会话文件。"""


class TreePreparation(TypedDict, total=False):
    """树导航的准备数据。"""

    targetId: str
    oldLeafId: str | None
    commonAncestorId: str | None
    entriesToSummarize: list[SessionEntry]
    userWantsSummary: bool
    customInstructions: str | None
    """摘要的自定义指令。"""

    replaceInstructions: bool | None
    """为 true 时，customInstructions 替换默认提示，而不是追加。"""

    label: str | None
    """要附加到分支摘要条目的标签。"""


class SessionBeforeTreeEvent(TypedDict, total=False):
    """在会话树中导航前触发（可取消）。"""

    type: Literal["session_before_tree"]
    preparation: TreePreparation
    signal: Any


class SessionTreeEvent(TypedDict, total=False):
    """在会话树中导航后触发。"""

    type: Literal["session_tree"]
    newLeafId: str | None
    oldLeafId: str | None
    summaryEntry: BranchSummaryEntry | None
    fromExtension: bool | None


SessionEvent = (
    SessionStartEvent
    | SessionBeforeSwitchEvent
    | SessionBeforeForkEvent
    | SessionBeforeCompactEvent
    | SessionCompactEvent
    | SessionShutdownEvent
    | SessionBeforeTreeEvent
    | SessionTreeEvent
)


# ============================================================================
# Agent 事件
# ============================================================================


class ContextEvent(TypedDict):
    """每次 LLM 调用前触发。可修改消息。"""

    type: Literal["context"]
    messages: list[AgentMessage]


class BeforeProviderRequestEvent(TypedDict):
    """提供者请求发送前触发。可替换负载。"""

    type: Literal["before_provider_request"]
    payload: Any


class AfterProviderResponseEvent(TypedDict):
    """提供者响应接收后、响应流消费前触发。"""

    type: Literal["after_provider_response"]
    status: int
    headers: dict[str, str]


class BeforeAgentStartEvent(TypedDict, total=False):
    """用户提交提示后、agent 循环前触发。"""

    type: Literal["before_agent_start"]
    prompt: str
    """原始用户提示文本（展开后）。"""

    images: list[ImageContent]
    """附加到用户提示的图片（如果有）。"""

    systemPrompt: str
    """完全组装的系统提示字符串。"""

    systemPromptOptions: BuildSystemPromptOptions
    """用于构建系统提示的结构化选项。"""


class AgentStartEvent(TypedDict):
    """agent 循环开始时触发。"""

    type: Literal["agent_start"]


class AgentEndEvent(TypedDict):
    """agent 循环结束时触发。"""

    type: Literal["agent_end"]
    messages: list[AgentMessage]


class TurnStartEvent(TypedDict):
    """每个轮次开始时触发。"""

    type: Literal["turn_start"]
    turnIndex: int
    timestamp: float


class TurnEndEvent(TypedDict):
    """每个轮次结束时触发。"""

    type: Literal["turn_end"]
    turnIndex: int
    message: AgentMessage
    toolResults: list[ToolResultMessage]


class MessageStartEvent(TypedDict):
    """消息开始时触发（user、assistant 或 toolResult）。"""

    type: Literal["message_start"]
    message: AgentMessage


class MessageUpdateEvent(TypedDict):
    """assistant 消息流式传输期间触发，带 token 级更新。"""

    type: Literal["message_update"]
    message: AgentMessage
    assistantMessageEvent: AssistantMessageEvent


class MessageEndEvent(TypedDict):
    """消息结束时触发。"""

    type: Literal["message_end"]
    message: AgentMessage


class ToolExecutionStartEvent(TypedDict):
    """工具开始执行时触发。"""

    type: Literal["tool_execution_start"]
    toolCallId: str
    toolName: str
    args: Any


class ToolExecutionUpdateEvent(TypedDict):
    """工具执行期间触发，带部分/流式输出。"""

    type: Literal["tool_execution_update"]
    toolCallId: str
    toolName: str
    args: Any
    partialResult: Any


class ToolExecutionEndEvent(TypedDict):
    """工具执行完成时触发。"""

    type: Literal["tool_execution_end"]
    toolCallId: str
    toolName: str
    result: Any
    isError: bool


# ============================================================================
# 模型事件
# ============================================================================

ModelSelectSource = Literal["set", "cycle", "restore"]


class ModelSelectEvent(TypedDict):
    """选择新模型时触发。"""

    type: Literal["model_select"]
    model: Model[Any]
    previousModel: Model[Any] | None
    source: ModelSelectSource


class ThinkingLevelSelectEvent(TypedDict):
    """选择新思考级别时触发。"""

    type: Literal["thinking_level_select"]
    level: ThinkingLevel
    previousLevel: ThinkingLevel


# ============================================================================
# 用户 Bash 事件
# ============================================================================


class UserBashEvent(TypedDict):
    """用户通过 ! 或 !! 前缀执行 bash 命令时触发。"""

    type: Literal["user_bash"]
    command: str
    """要执行的命令。"""

    excludeFromContext: bool
    """为 true 表示使用了 !! 前缀（从 LLM 上下文排除）。"""

    cwd: str
    """当前工作目录。"""


# ============================================================================
# 输入事件
# ============================================================================

InputSource = Literal["interactive", "rpc", "extension"]
"""用户输入的来源。"""


class InputEvent(TypedDict, total=False):
    """收到用户输入、agent 处理前触发。"""

    type: Literal["input"]
    text: str
    """输入文本。"""

    images: list[ImageContent]
    """附加的图片（如果有）。"""

    source: InputSource
    """输入来源。"""

    streamingBehavior: Literal["steer", "followUp"]
    """流式传输期间输入的投递方式；空闲时为 None。"""


InputEventResult = (
    dict[str, Any]  # {"action": "continue"}
    | dict[str, Any]  # {"action": "transform", "text": str, "images"?: ...}
    | dict[str, Any]  # {"action": "handled"}
)
"""输入事件处理器的结果：``continue`` / ``transform`` / ``handled``。"""


# ============================================================================
# 工具事件
# ============================================================================


class ToolCallEventBase(TypedDict):
    type: Literal["tool_call"]
    toolCallId: str


class BashToolCallEvent(ToolCallEventBase):
    toolName: Literal["bash"]
    input: BashToolInput


class ReadToolCallEvent(ToolCallEventBase):
    toolName: Literal["read"]
    input: ReadToolInput


class EditToolCallEvent(ToolCallEventBase):
    toolName: Literal["edit"]
    input: EditToolInput


class WriteToolCallEvent(ToolCallEventBase):
    toolName: Literal["write"]
    input: WriteToolInput


class GrepToolCallEvent(ToolCallEventBase):
    toolName: Literal["grep"]
    input: GrepToolInput


class FindToolCallEvent(ToolCallEventBase):
    toolName: Literal["find"]
    input: FindToolInput


class LsToolCallEvent(ToolCallEventBase):
    toolName: Literal["ls"]
    input: LsToolInput


class CustomToolCallEvent(ToolCallEventBase):
    toolName: str
    input: dict[str, Any]


ToolCallEvent = (
    BashToolCallEvent
    | ReadToolCallEvent
    | EditToolCallEvent
    | WriteToolCallEvent
    | GrepToolCallEvent
    | FindToolCallEvent
    | LsToolCallEvent
    | CustomToolCallEvent
)
"""工具执行前触发。可阻止。

``event.input`` 是可变的。就地修改它可在执行前修补工具参数。
后续的 ``tool_call`` 处理器会看到之前的修改。
修改后不重新验证。
"""


class ToolResultEventBase(TypedDict, total=False):
    type: Literal["tool_result"]
    toolCallId: str
    input: dict[str, Any]
    content: list[TextContent | ImageContent]
    isError: bool


class BashToolResultEvent(ToolResultEventBase):
    toolName: Literal["bash"]
    details: BashToolDetails | None


class ReadToolResultEvent(ToolResultEventBase):
    toolName: Literal["read"]
    details: ReadToolDetails | None


class EditToolResultEvent(ToolResultEventBase):
    toolName: Literal["edit"]
    details: EditToolDetails | None


class WriteToolResultEvent(ToolResultEventBase):
    toolName: Literal["write"]
    details: Any


class GrepToolResultEvent(ToolResultEventBase):
    toolName: Literal["grep"]
    details: GrepToolDetails | None


class FindToolResultEvent(ToolResultEventBase):
    toolName: Literal["find"]
    details: FindToolDetails | None


class LsToolResultEvent(ToolResultEventBase):
    toolName: Literal["ls"]
    details: LsToolDetails | None


class CustomToolResultEvent(ToolResultEventBase):
    toolName: str
    details: Any


ToolResultEvent = (
    BashToolResultEvent
    | ReadToolResultEvent
    | EditToolResultEvent
    | WriteToolResultEvent
    | GrepToolResultEvent
    | FindToolResultEvent
    | LsToolResultEvent
    | CustomToolResultEvent
)
"""工具执行后触发。可修改结果。"""


def _field(event: Any, name: str) -> Any:
    """从 dict 事件读取字段（历史上也兼容属性访问的对象）。"""
    return event.get(name) if isinstance(event, dict) else getattr(event, name, None)


# ToolResultEvent 的类型守卫
def isBashToolResult(e: ToolResultEvent) -> TypeGuard[BashToolResultEvent]:  # noqa: N802 - 扩展 API/协议名
    return _field(e, "toolName") == "bash"


def isReadToolResult(e: ToolResultEvent) -> TypeGuard[ReadToolResultEvent]:  # noqa: N802 - 扩展 API/协议名
    return _field(e, "toolName") == "read"


def isEditToolResult(e: ToolResultEvent) -> TypeGuard[EditToolResultEvent]:  # noqa: N802 - 扩展 API/协议名
    return _field(e, "toolName") == "edit"


def isWriteToolResult(e: ToolResultEvent) -> TypeGuard[WriteToolResultEvent]:  # noqa: N802 - 扩展 API/协议名
    return _field(e, "toolName") == "write"


def isGrepToolResult(e: ToolResultEvent) -> TypeGuard[GrepToolResultEvent]:  # noqa: N802 - 扩展 API/协议名
    return _field(e, "toolName") == "grep"


def isFindToolResult(e: ToolResultEvent) -> TypeGuard[FindToolResultEvent]:  # noqa: N802 - 扩展 API/协议名
    return _field(e, "toolName") == "find"


def isLsToolResult(e: ToolResultEvent) -> TypeGuard[LsToolResultEvent]:  # noqa: N802 - 扩展 API/协议名
    return _field(e, "toolName") == "ls"


def isToolCallEventType(tool_name: str, event: ToolCallEvent) -> bool:  # noqa: N802 - 扩展 API/协议名
    """按工具名收窄 ``ToolCallEvent`` 的类型守卫。

    内置工具名会自动收窄；自定义工具传入自己的名称。
    """
    return _field(event, "toolName") == tool_name


"""所有事件类型的联合。"""
ExtensionEvent = (
    ProjectTrustEvent
    | ResourcesDiscoverEvent
    | SessionEvent
    | ContextEvent
    | BeforeProviderRequestEvent
    | AfterProviderResponseEvent
    | BeforeAgentStartEvent
    | AgentStartEvent
    | AgentEndEvent
    | TurnStartEvent
    | TurnEndEvent
    | MessageStartEvent
    | MessageUpdateEvent
    | MessageEndEvent
    | ToolExecutionStartEvent
    | ToolExecutionUpdateEvent
    | ToolExecutionEndEvent
    | ModelSelectEvent
    | ThinkingLevelSelectEvent
    | UserBashEvent
    | InputEvent
    | ToolCallEvent
    | ToolResultEvent
)


# ============================================================================
# 事件结果
# ============================================================================


class ContextEventResult(TypedDict, total=False):
    messages: list[AgentMessage]


BeforeProviderRequestEventResult = Any


class ToolCallEventResult(TypedDict, total=False):
    """``tool_call`` 处理器的结果。"""

    block: bool
    """阻止工具执行。要修改参数，请改为就地修改 ``event.input``。"""

    reason: str


class UserBashEventResult(TypedDict, total=False):
    """user_bash 事件处理器的结果。"""

    operations: BashOperations
    """执行时使用的自定义操作。"""

    result: BashResult
    """完整替换：扩展已处理执行，使用此结果。"""


class ToolResultEventResult(TypedDict, total=False):
    content: list[TextContent | ImageContent]
    details: Any
    isError: bool


class BeforeAgentStartEventResult(TypedDict, total=False):
    message: CustomMessage
    """替换本轮用户可见的自定义消息。"""

    systemPrompt: str
    """替换本轮的系统提示。多个扩展返回此值时会链式处理。"""


class SessionBeforeSwitchResult(TypedDict, total=False):
    cancel: bool


class SessionBeforeForkResult(TypedDict, total=False):
    cancel: bool
    skipConversationRestore: bool


class SessionBeforeCompactResult(TypedDict, total=False):
    cancel: bool
    compaction: CompactionResult


class SessionBeforeTreeSummary(TypedDict, total=False):
    summary: str
    details: Any


class SessionBeforeTreeResult(TypedDict, total=False):
    cancel: bool
    summary: SessionBeforeTreeSummary
    customInstructions: str
    """覆盖摘要的自定义指令。"""

    replaceInstructions: bool
    """覆盖 customInstructions 是否替换默认提示。"""

    label: str
    """覆盖要附加到分支摘要条目的标签。"""


# ============================================================================
# 消息渲染
# ============================================================================


class MessageRenderOptions(TypedDict):
    expanded: bool


MessageRenderer = Callable[
    [CustomMessage, MessageRenderOptions, "Theme"], "Component | None"
]
"""``(message, options, theme) -> Component | None``。"""


# ============================================================================
# 命令注册
# ============================================================================


class RegisteredCommandOptions(TypedDict, total=False):
    """``Omit<RegisteredCommand, "name" | "sourceInfo">``。"""

    description: str
    getArgumentCompletions: Callable[[str], Any]
    """``(argumentPrefix) -> AutocompleteItem[] | None | Awaitable[...]``。"""

    handler: Callable[..., Any]


class RegisteredCommand(TypedDict, total=False):
    name: Required[str]
    sourceInfo: SourceInfo
    description: str
    getArgumentCompletions: Callable[[str], Any]
    handler: Callable[..., Any]


class ResolvedCommand(RegisteredCommand, total=False):
    invocationName: str


# ============================================================================
# 扩展 API
# ============================================================================

ExtensionHandler = Callable[..., Any]
"""事件的处理器函数类型：``(event, ctx) -> R | Awaitable[R | None]``。"""


class ExtensionAPI(Protocol):
    """传递给扩展工厂函数的 ExtensionAPI。"""

    # ------------------------------------------------------------------
    # 事件订阅
    # ------------------------------------------------------------------

    def on(self, event: str, handler: Callable[..., Any]) -> None:
        """订阅扩展事件（``"session_start"``、``"tool_call"`` 等）。"""
        ...

    # ------------------------------------------------------------------
    # 工具注册
    # ------------------------------------------------------------------

    def registerTool(self, tool: ToolDefinition) -> None:  # noqa: N802 - 扩展 API/协议名
        """注册 LLM 可调用的工具。"""
        ...

    # ------------------------------------------------------------------
    # 命令、快捷键、标志注册
    # ------------------------------------------------------------------

    def registerCommand(self, name: str, options: RegisteredCommandOptions) -> None:  # noqa: N802 - 扩展 API/协议名
        """注册自定义命令。"""
        ...

    def registerShortcut(self, shortcut: str, options: dict[str, Any]) -> None:  # noqa: N802 - 扩展 API/协议名
        """注册键盘快捷键（``KeyId``）。"""
        ...

    def registerFlag(self, name: str, options: FlagOptions) -> None:  # noqa: N802 - 扩展 API/协议名
        """注册 CLI 标志。"""
        ...

    def getFlag(self, name: str) -> bool | str | None:  # noqa: N802 - 扩展 API/协议名
        """获取已注册 CLI 标志的值。"""
        ...

    # ------------------------------------------------------------------
    # 消息渲染
    # ------------------------------------------------------------------

    def registerMessageRenderer(  # noqa: N802 - 扩展 API/协议名
        self,
        customType: str,  # noqa: N803 - 扩展 API/协议名
        renderer: MessageRenderer,  # noqa: N803 - 扩展 API/协议名
    ) -> None:
        """为 CustomMessageEntry 注册自定义渲染器。"""
        ...

    # ------------------------------------------------------------------
    # 动作
    # ------------------------------------------------------------------

    def sendMessage(  # noqa: N802 - 扩展 API/协议名
        self, message: CustomMessage, options: SendMessageOptions | None = None
    ) -> None:
        """向会话发送自定义消息。"""
        ...

    def sendUserMessage(  # noqa: N802 - 扩展 API/协议名
        self, content: Any, options: SendUserMessageOptions | None = None
    ) -> None:
        """向 agent 发送用户消息。始终触发一个轮次。

        agent 流式传输时，使用 ``deliverAs`` 指定消息的排队方式。
        """
        ...

    def appendEntry(self, customType: str, data: Any = None) -> None:  # noqa: N802, N803 - 扩展 API/协议名
        """追加自定义条目到会话以持久化状态（不发送给 LLM）。"""
        ...

    # ------------------------------------------------------------------
    # 会话元数据
    # ------------------------------------------------------------------

    def setSessionName(self, name: str) -> None:  # noqa: N802 - 扩展 API/协议名
        """设置会话显示名称（显示在会话选择器中）。"""
        ...

    def getSessionName(self) -> str | None:  # noqa: N802 - 扩展 API/协议名
        """获取当前会话名称（如果已设置）。"""
        ...

    def setLabel(self, entryId: str, label: str | None) -> None:  # noqa: N802, N803 - 扩展 API/协议名
        """在条目上设置或清除标签。标签是用户定义的书签/导航标记。"""
        ...

    def exec(
        self,
        command: str,
        args: list[str],
        options: Any | None = None,
    ) -> Awaitable[Any]:
        """执行 shell 命令（输入 ``ExecOptions``，输出 ``ExecResult``）。"""
        ...

    def getActiveTools(self) -> list[str]:  # noqa: N802 - 扩展 API/协议名
        """获取当前活动工具名称列表。"""
        ...

    def getAllTools(self) -> list[ToolInfo]:  # noqa: N802 - 扩展 API/协议名
        """获取所有配置的工具及其参数模式、提示指南和来源元数据。"""
        ...

    def setActiveTools(self, toolNames: list[str]) -> None:  # noqa: N802, N803 - 扩展 API/协议名
        """按名称设置活动工具。"""
        ...

    def getCommands(self) -> list[SlashCommandInfo]:  # noqa: N802 - 扩展 API/协议名
        """获取当前会话可用的斜杠命令。"""
        ...

    # ------------------------------------------------------------------
    # 模型和思考级别
    # ------------------------------------------------------------------

    def setModel(self, model: Model[Any]) -> Awaitable[bool]:  # noqa: N802 - 扩展 API/协议名
        """设置当前模型。无可用 API 密钥时返回 False。"""
        ...

    def getThinkingLevel(self) -> ThinkingLevel:  # noqa: N802 - 扩展 API/协议名
        """获取当前思考级别。"""
        ...

    def setThinkingLevel(self, level: ThinkingLevel) -> None:  # noqa: N802 - 扩展 API/协议名
        """设置思考级别（按模型能力钳制）。"""
        ...

    # ------------------------------------------------------------------
    # 提供者注册
    # ------------------------------------------------------------------

    def registerProvider(self, name: str, config: ProviderConfig) -> None:  # noqa: N802 - 扩展 API/协议名
        """注册或覆盖模型提供者。"""
        ...

    def unregisterProvider(self, name: str) -> None:  # noqa: N802 - 扩展 API/协议名
        """注销之前注册的提供者。"""
        ...

    @property
    def events(self) -> EventBus:
        """扩展通信的共享事件总线。"""
        ...


class FlagOptions(TypedDict, total=False):
    description: str
    type: Literal["boolean", "string"]
    default: bool | str


# ============================================================================
# 提供者注册类型
# ============================================================================


class ProviderModelConfig(TypedDict, total=False):
    """提供者内模型的配置。"""

    id: str
    """模型 ID（例如 "claude-sonnet-4-20250514"）。"""

    name: str
    """显示名称（例如 "Claude 4 Sonnet"）。"""

    api: Api
    """该模型的 API 类型覆盖。"""

    baseUrl: str
    """该模型的 API 端点 URL 覆盖。"""

    reasoning: bool
    """模型是否支持扩展思考。"""

    thinkingLevelMap: Any
    """将 seed 思考级别映射到提供者/模型特定值；None 表示该级别不支持。"""

    input: list[ModelInputModality]
    """支持的输入类型。"""

    cost: dict[str, float]
    """每 token 成本（``{"input", "output", "cacheRead", "cacheWrite"}``）。"""

    contextWindow: int
    """最大上下文窗口大小（token 数）。"""

    maxTokens: int
    """最大输出 token 数。"""

    headers: dict[str, str]
    """该模型的自定义请求头。"""

    compat: Any
    """OpenAI 兼容设置。"""


class ProviderOAuthConfig(TypedDict, total=False):
    """用于 /login 支持的 OAuth 提供者。``id`` 由提供者名称自动设置。"""

    name: str
    """登录 UI 中提供者的显示名称。"""

    login: Callable[..., Any]
    """``(callbacks: OAuthLoginCallbacks) -> Awaitable[OAuthCredentials]``。"""

    refreshToken: Callable[..., Any]
    """``(credentials: OAuthCredentials) -> Awaitable[OAuthCredentials]``。"""

    getApiKey: Callable[..., Any]
    """``(credentials: OAuthCredentials) -> str``。"""

    modifyModels: Callable[..., Any]
    """可选：修改该提供者的模型（例如根据凭据更新 baseUrl）。"""


class ProviderConfig(TypedDict, total=False):
    """通过 ``seed.registerProvider()`` 注册提供者的配置。"""

    name: str
    """UI 中提供者的显示名称。"""

    baseUrl: str
    """API 端点的基础 URL。定义模型时必需。"""

    apiKey: str
    """API 密钥字面值、环境插值（$ENV_VAR 或 ${ENV_VAR}）或前导 !command。"""

    api: Api
    """API 类型。定义模型时在提供者或模型级别必需。"""

    streamSimple: Callable[..., Any]
    """自定义 API 的可选 streamSimple 处理器。"""

    headers: dict[str, str]
    """请求中包含的自定义请求头。"""

    authHeader: bool
    """为 true 时，使用解析后的 API 密钥添加 Authorization: Bearer 请求头。"""

    models: list[ProviderModelConfig]
    """要注册的模型。提供时替换该提供者的所有现有模型。"""

    oauth: ProviderOAuthConfig
    """用于 /login 支持的 OAuth 提供者。"""


ExtensionFactory = Callable[[ExtensionAPI], Any]
"""扩展工厂函数类型。支持同步和异步初始化。"""


# ============================================================================
# 已加载扩展类型
# ============================================================================


class RegisteredTool(TypedDict, total=False):
    definition: Required[ToolDefinition]
    sourceInfo: SourceInfo


class ExtensionFlag(TypedDict, total=False):
    name: str
    description: str
    type: Literal["boolean", "string"]
    default: bool | str
    extensionPath: str


class ExtensionShortcut(TypedDict, total=False):
    shortcut: str
    description: str
    handler: Callable[..., Any]
    extensionPath: Required[str]


HandlerFn = Callable[..., Awaitable[Any]]

SendMessageHandler = Callable[..., None]
"""``<T = unknown>(message, options?) -> void``。"""

SendUserMessageHandler = Callable[..., None]
"""``(content, options?) -> void``。"""

AppendEntryHandler = Callable[..., None]
"""``<T = unknown>(customType, data?) -> void``。"""

SetSessionNameHandler = Callable[[str], None]

GetSessionNameHandler = Callable[[], "str | None"]

GetActiveToolsHandler = Callable[[], list[str]]


class ToolInfo(TypedDict, total=False):
    """工具信息，包含名称、描述、参数模式、提示指南和来源元数据。"""

    name: str
    description: str
    parameters: Any
    promptGuidelines: list[str]
    sourceInfo: SourceInfo


GetAllToolsHandler = Callable[[], list[ToolInfo]]

GetCommandsHandler = Callable[[], list[SlashCommandInfo]]

SetActiveToolsHandler = Callable[[list[str]], None]

RefreshToolsHandler = Callable[[], None]

SetModelHandler = Callable[["Model[Any]"], Awaitable[bool]]

GetThinkingLevelHandler = Callable[[], "ThinkingLevel"]

SetThinkingLevelHandler = Callable[["ThinkingLevel"], None]

SetLabelHandler = Callable[[str, "str | None"], None]


class PendingProviderRegistration(TypedDict, total=False):
    """扩展加载期间排队的提供者注册。"""

    name: Required[str]
    config: Required[ProviderConfig]
    extensionPath: Required[str]


class ExtensionActions(TypedDict, total=False):
    """``seed.*`` API 方法的动作实现。

    提供给 ``runner.initialize()``，复制到共享运行时。
    """

    sendMessage: SendMessageHandler
    sendUserMessage: SendUserMessageHandler
    appendEntry: AppendEntryHandler
    setSessionName: SetSessionNameHandler
    getSessionName: GetSessionNameHandler
    setLabel: SetLabelHandler
    getActiveTools: GetActiveToolsHandler
    getAllTools: GetAllToolsHandler
    setActiveTools: SetActiveToolsHandler
    refreshTools: RefreshToolsHandler
    getCommands: GetCommandsHandler
    setModel: SetModelHandler
    getThinkingLevel: GetThinkingLevelHandler
    setThinkingLevel: SetThinkingLevelHandler


class ExtensionContextActions(TypedDict, total=False):
    """``ExtensionContext``（事件处理器中的 ``ctx.*``）的动作。所有模式都需要。"""

    getModel: Required[Callable[[], Model[Any] | None]]
    isIdle: Required[Callable[[], bool]]
    isProjectTrusted: Required[Callable[[], bool]]
    getSignal: Required[Callable[[], Any | None]]
    abort: Required[Callable[[], None]]
    hasPendingMessages: Required[Callable[[], bool]]
    shutdown: Required[Callable[[], None]]
    getContextUsage: Required[Callable[[], ContextUsage | None]]
    compact: Required[Callable[..., None]]
    getSystemPrompt: Required[Callable[[], str]]
    getSystemPromptOptions: Callable[[], BuildSystemPromptOptions]


class NewSessionHandlerOptions(TypedDict, total=False):
    parentSession: str
    setup: Callable[[SessionManager], Awaitable[None]]
    withSession: Callable[[ReplacedSessionContext], Awaitable[None]]


class ForkHandlerOptions(TypedDict, total=False):
    position: Literal["before", "at"]
    withSession: Callable[[ReplacedSessionContext], Awaitable[None]]


class NavigateTreeOptions(TypedDict, total=False):
    summarize: bool
    customInstructions: str
    replaceInstructions: bool
    label: str


class SwitchSessionOptions(TypedDict, total=False):
    withSession: Callable[[ReplacedSessionContext], Awaitable[None]]


class ExtensionCommandContextActions(TypedDict, total=False):
    """``ExtensionCommandContext``（命令处理器中的 ``ctx.*``）的动作。

    仅交互模式需要，扩展命令可调用时。
    """

    waitForIdle: Callable[[], Awaitable[None]]
    newSession: Callable[..., Awaitable[dict[str, bool]]]
    fork: Callable[..., Awaitable[dict[str, bool]]]
    navigateTree: Callable[..., Awaitable[dict[str, bool]]]
    switchSession: Callable[..., Awaitable[dict[str, bool]]]
    reload: Callable[[], Awaitable[None]]


DEFAULT_STALE_CTX_MESSAGE = (
    "This extension ctx is stale after session replacement or reload. Do not use a captured seed or command "
    "ctx after ctx.newSession(), ctx.fork(), ctx.switchSession(), or ctx.reload(). For newSession, fork, and "
    "switchSession, move post-replacement work into withSession and use the ctx passed to withSession. "
    "For reload, do not use the old ctx after await ctx.reload()."
)

_NOT_INITIALIZED_MESSAGE = "Extension runtime not initialized. Action methods cannot be called during extension loading."


class ExtensionRuntime:
    """完整运行时 = 状态 + 动作。

    由加载器创建时带抛出异常的动作存根，由
    ``runner.initialize()``（``bind_core()``）完成。动作属性被替换为
    普通可调用对象，因此 ``runtime.sendMessage(msg, options)`` 与
    ``ExtensionActions`` 处理器匹配。
    """

    sendMessage: SendMessageHandler
    sendUserMessage: SendUserMessageHandler
    appendEntry: AppendEntryHandler
    setSessionName: SetSessionNameHandler
    getSessionName: GetSessionNameHandler
    setLabel: SetLabelHandler
    getActiveTools: GetActiveToolsHandler
    getAllTools: GetAllToolsHandler
    setActiveTools: SetActiveToolsHandler
    refreshTools: RefreshToolsHandler
    getCommands: GetCommandsHandler
    setModel: SetModelHandler
    getThinkingLevel: GetThinkingLevelHandler
    setThinkingLevel: SetThinkingLevelHandler

    flagValues: dict[str, bool | str]  # noqa: N815 - 扩展 API/协议名
    pendingProviderRegistrations: list[PendingProviderRegistration]  # noqa: N815 - 扩展 API/协议名
    staleMessage: str | None  # noqa: N815 - 扩展 API/协议名

    def __init__(self) -> None:
        self.flagValues = {}
        self.pendingProviderRegistrations = []
        self.staleMessage = None
        self.sendMessage = _notInitialized
        self.sendUserMessage = _notInitialized
        self.appendEntry = _notInitialized
        self.setSessionName = _notInitialized
        self.getSessionName = _notInitialized
        self.setLabel = _notInitialized
        self.getActiveTools = _notInitialized
        self.getAllTools = _notInitialized
        self.setActiveTools = _notInitialized
        # registerTool() 在扩展加载期间有效；refresh 仅在绑定后需要。
        self.refreshTools = _noop
        self.getCommands = _notInitialized
        self.setModel = _notInitializedReject
        self.getThinkingLevel = _notInitialized
        self.setThinkingLevel = _notInitialized

    def assertActive(self) -> None:  # noqa: N802 - 扩展 API/协议名
        """此扩展实例在运行时替换后过期时抛出。"""
        if self.staleMessage:
            raise RuntimeError(self.staleMessage)

    def invalidate(self, message: str | None = None) -> None:
        """运行时替换或重新加载后将此扩展实例标记为过期。"""
        if self.staleMessage is None:
            self.staleMessage = message or DEFAULT_STALE_CTX_MESSAGE

    def registerProvider(  # noqa: N802 - 扩展 API/协议名
        self,
        name: str,
        config: ProviderConfig,
        extensionPath: str = "<unknown>",  # noqa: N803 - 扩展 API/协议名
    ) -> None:
        """注册提供者。

        ``bind_core()`` 之前：排队注册。``bind_core()`` 之后：直接调用
        ModelRegistry 以立即生效。
        """
        self.pendingProviderRegistrations.append(
            {"name": name, "config": config, "extensionPath": extensionPath}
        )

    def unregisterProvider(self, name: str, extensionPath: str | None = None) -> None:  # noqa: N802, N803 - 扩展 API/协议名
        """注销提供者。绑定前仅从待处理队列移除。"""
        self.pendingProviderRegistrations = [
            registration
            for registration in self.pendingProviderRegistrations
            if registration["name"] != name
        ]


def _notInitialized(*_args: Any, **_kwargs: Any) -> Any:  # noqa: N802 - 扩展 API/协议名
    raise RuntimeError(_NOT_INITIALIZED_MESSAGE)


def _noop(*_args: Any, **_kwargs: Any) -> None:
    return None


def _notInitializedReject(*_args: Any, **_kwargs: Any) -> Awaitable[Any]:  # noqa: N802 - 扩展 API/协议名
    return _rejected()


async def _rejected() -> Any:
    raise RuntimeError("Extension runtime not initialized")


class Extension(TypedDict, total=False):
    """已加载扩展，包含所有注册项。"""

    path: Required[str]
    resolvedPath: Required[str]
    sourceInfo: Required[SourceInfo]
    handlers: Required[dict[str, list[Callable[..., Any]]]]
    tools: Required[dict[str, RegisteredTool]]
    messageRenderers: Required[dict[str, MessageRenderer]]
    commands: Required[dict[str, RegisteredCommand]]
    flags: Required[dict[str, ExtensionFlag]]
    shortcuts: Required[dict[str, ExtensionShortcut]]


class LoadError(TypedDict):
    path: str
    error: str


class LoadExtensionsResult(TypedDict, total=False):
    """加载扩展的结果。"""

    extensions: Required[list[Extension]]
    errors: Required[list[LoadError]]
    runtime: Required[ExtensionRuntime]
    """共享运行时 - 在 ``runner.initialize()`` 之前动作是抛出异常的存根。"""


# ============================================================================
# 扩展错误
# ============================================================================


class ExtensionError(TypedDict, total=False):
    extensionPath: str
    event: str
    error: str
    stack: str | None

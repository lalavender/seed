"""AgentSession 的前一半：会话状态与对话流。

``AgentSession`` 是应用层唯一的会话对象，代码量超过三千行，按行数切成两个文件。
本文件持有全部状态字段（``__init__``）、prompt 管线、agent 事件扇出、steering 与
follow-up 队列、模型与思考等级管理；工具注册、扩展绑定、压缩、重试、bash、
树导航、统计与导出在 ``agent_session.py``。

文件末尾的九个抽象方法由 ``AgentSession`` 实现，``abc`` 会在缺少实现时拒绝实例化。
"""

import asyncio
import inspect
import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict, cast

from agent.abort import AbortController
from agent.agent import Agent
from agent.agent_loop import default_stream_fn as agent_default_stream_fn
from agent.harness.compaction import (
    estimate_tokens,
)
from agent.harness.session import (
    SessionManager,
)
from agent.types import (
    AgentEvent,
    AgentMessage,
    AgentState,
    AgentTool,
    QueueMode,
    ThinkingLevel,
)
from agent.types import (
    CustomMessage as AgentCustomMessage,
)
from agent.utils import maybe_await, now_ms, spawn
from ai.model.thinking import (
    clamp_thinking_level,
    get_supported_thinking_levels,
    models_are_equal,
)
from ai.providers.schema.model import MODEL_THINKING_LEVELS
from ai.session_resources import cleanup_session_resources
from ai.types import (
    ImageContent,
    Model,
    SimpleStreamOptions,
    TextContent,
)
from ai.utils.cache_warming import cache_lifetime_seconds, should_warm_cache
from coding_agent.utils.serialization import strip_frontmatter

from ..app_config import DEFAULT_THINKING_LEVEL
from .extensions.runner import (
    ExtensionErrorListener,
    ExtensionRunner,
    ShutdownHandler,
)
from .extensions.types import ToolInfo
from .model_access import (
    format_no_api_key_found_message,
    format_no_model_selected_message,
)
from .prompting import BuildSystemPromptOptions, build_system_prompt
from .resources import PromptTemplate, expand_prompt_template
from .runtime import BashExecutionMessage, CustomMessage
from .settings import SettingsManager
from .workspace import SourceInfo

if TYPE_CHECKING:
    from .extensions.types import (
        ContextUsage,
        ExtensionCommandContextActions,
        ExtensionMode,
        ExtensionUIContext,
        InputSource,
        MessageEndEvent,
        MessageStartEvent,
        MessageUpdateEvent,
        ModelSelectSource,
        SessionStartEvent,
        ToolDefinition,
        ToolExecutionEndEvent,
        ToolExecutionStartEvent,
        ToolExecutionUpdateEvent,
        TurnEndEvent,
        TurnStartEvent,
    )
    from .model_access import ModelRegistry
    from .resources import ResourceLoader

# ============================================================================
# Skill Block Parsing
# ============================================================================


class ParsedSkillBlock(TypedDict, total=False):
    """用户消息中解析出的技能块。"""

    name: str
    location: str
    content: str
    user_message: str | None


# ``$`` in JavaScript matches only the absolute end of the input, so ``\Z`` keeps
# the same anchoring when a skill block is followed by a trailing newline.
SKILL_BLOCK_PATTERN = re.compile(
    r'^<skill name="([^"]+)" location="([^"]+)">\n([\s\S]*?)\n</skill>(?:\n\n([\s\S]+))?\Z'
)


def parse_skill_block(text: str) -> ParsedSkillBlock | None:
    """从消息文本中解析技能块，若文本不包含技能块则返回 ``None``。"""
    match = SKILL_BLOCK_PATTERN.match(text)
    if not match:
        return None
    user_message = match.group(4).strip() if match.group(4) else None
    return ParsedSkillBlock(
        name=match.group(1),
        location=match.group(2),
        content=match.group(3),
        user_message=user_message or None,
    )


# Session-specific events that extend the core AgentEvent. Each variant is a
# plain ``dict[str, Any]``/dict at runtime; the shapes are:
#
#   - every ``AgentEvent`` except ``agent_end``
#   - ``{"type": "agent_end", "messages": [...], "willRetry": bool}``
#   - ``{"type": "queue_update", "steering": [...], "followUp": [...]}``
#   - ``{"type": "compaction_start", "reason": "manual" | "threshold" | "overflow"}``
#   - ``{"type": "session_info_changed", "name": str | None}``
#   - ``{"type": "thinking_level_changed", "level": ThinkingLevel}``
#   - ``{"type": "compaction_end", "reason": ..., "result": ..., "aborted": bool,
#      "willRetry": bool, "errorMessage": str}``
#   - ``{"type": "auto_retry_start", "attempt", "maxAttempts", "delayMs", "errorMessage"}``
#   - ``{"type": "auto_retry_end", "success", "attempt", "finalError"}``
AgentSessionEvent = dict[str, Any]

AgentSessionEventListener = Callable[[AgentSessionEvent], Any]
"""agent 会话事件的监听器函数。"""

# ============================================================================
# Types
# ============================================================================


class AgentSessionConfig(TypedDict, total=False):
    """`:class:`AgentSession` 的配置。"""

    agent: Agent
    sessionManager: SessionManager
    settingsManager: SettingsManager
    cwd: str
    #: Models to cycle through with Ctrl+P (from --models flag)
    scopedModels: (
        list[dict[str, Any]] | None
    )  # {"model": Model, "thinkingLevel": ThinkingLevel}
    #: Resource loader for skills, prompts, themes, context files, system prompt
    resourceLoader: ResourceLoader
    #: SDK custom tools registered outside extensions
    customTools: list[ToolDefinition] | None
    #: Model registry for API key resolution and model discovery
    modelRegistry: ModelRegistry
    #: Initial active built-in tool names. Default: [read, bash, edit, write]
    initialActiveToolNames: list[str]
    #: Optional allowlist of tool names. When provided, only these tool names are exposed.
    allowedToolNames: list[str] | None
    #: Optional denylist of tool names. When provided, these tool names are not exposed.
    excludedToolNames: list[str] | None
    #: Override base tools (useful for custom runtimes).
    #:
    #: These are synthesized into minimal ToolDefinitions internally so AgentSession can keep
    #: a definition-first registry even when callers provide plain AgentTool instances.
    baseToolsOverride: dict[str, AgentTool]
    #: Mutable ref used by Agent to access the current ExtensionRunner
    extensionRunnerRef: dict[str, Any]  # {"current": ExtensionRunner | None}
    #: Session start event metadata emitted when extensions bind to this runtime.
    sessionStartEvent: SessionStartEvent | None


class ExtensionBindings(TypedDict, total=False):
    """活动模式交予扩展的运行时绑定。"""

    uiContext: ExtensionUIContext
    mode: ExtensionMode
    commandContextActions: ExtensionCommandContextActions
    abortHandler: Callable[[], Any]
    shutdownHandler: ShutdownHandler
    onError: ExtensionErrorListener


class PromptOptions(TypedDict, total=False):
    """`:meth:`AgentSession.prompt` 的选项。"""

    #: Whether to expand file-based prompt templates (default: true)
    expandPromptTemplates: bool
    #: Image attachments
    images: list[ImageContent] | None
    #: When streaming, how to queue the message: "steer" (interrupt) or "followUp" (wait).
    streamingBehavior: str | None
    #: Source of input for extension input event handlers. Defaults to "interactive".
    source: InputSource
    #: Internal hook used by RPC mode to observe prompt preflight acceptance or rejection.
    preflightResult: Callable[[bool], None]


class ModelCycleResult(TypedDict, total=False):
    """`:meth:`AgentSession.cycleModel` 的结果。"""

    model: Model
    thinkingLevel: ThinkingLevel
    #: Whether cycling through scoped models (--models flag) or all available
    isScoped: bool


class SessionStats(TypedDict, total=False):
    """`/session` 命令的会话统计。"""

    sessionFile: str | None
    sessionId: str
    userMessages: int
    assistantMessages: int
    toolCalls: int
    toolResults: int
    totalMessages: int
    tokens: dict[str, int]  # input/output/cacheRead/cacheWrite/total
    cost: float
    perModel: dict[str, dict[str, Any]]
    contextUsage: ContextUsage | None


class ToolDefinitionEntry(TypedDict):
    """已注册的工具定义及其来源。"""

    definition: ToolDefinition
    sourceInfo: SourceInfo


def estimate_messages_tokens(messages: list[AgentMessage]) -> int:
    """累加每条消息的估算 token 数。"""
    tokens = 0
    for message in messages:
        tokens += estimate_tokens(message)
    return tokens


# ============================================================================
# Constants
# ============================================================================

#: Standard thinking levels
THINKING_LEVELS: list[ThinkingLevel] = list(MODEL_THINKING_LEVELS)


def _fire_and_forget(awaitable: Any) -> None:
    """启动一个不等待的协程，对应源码中的 ``void promise``。

    若无运行中的事件循环则无法等待，因此关闭协程以避免“never awaited”警告。
    本模块所有异步流程都在循环中运行；仅同步 UI 回调可能到达此状态。
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        if inspect.iscoroutine(awaitable):
            awaitable.close()
        return
    spawn(awaitable)


def _uses_default_stream_fn(stream_fn: Any) -> bool:
    """匹配源码中的 ``agent.streamFn === streamSimple``。

    默认入口是 agent 包的 Models 分派器；coding_agent 始终注入自己的 streamFn。
    """
    return stream_fn is agent_default_stream_fn


class _CompactionModels:
    """compaction 模块的模型调用接缝：用本层的 auth 与 streamFn 完成摘要请求。"""

    def __init__(
        self,
        api_key: str | None = None,
        headers: dict[str, str] | None = None,
        env: dict[str, str] | None = None,
        stream_fn: Any = None,
    ) -> None:
        self.api_key = api_key
        self.headers = headers
        self.env = env
        self.stream_fn = stream_fn

    async def complete_simple(
        self, model: Model, context: Any, options: dict[str, Any] | None = None
    ) -> Any:
        """通过本层 auth 与 stream_fn 完成一次摘要请求。"""
        request_options = {
            "apiKey": self.api_key,
            "headers": self.headers,
            "env": self.env,
            **(options or {}),
        }
        if self.stream_fn is None:
            stream = agent_default_stream_fn(
                model, context, cast("SimpleStreamOptions", request_options)
            )
            return await stream.result()
        return await (await self.stream_fn(model, context, request_options)).result()


def _unwrap_compaction(result: Any) -> Any:
    """取出 compaction 结果；取消映射为本层既有的取消错误。"""
    if not result["ok"]:
        error = result["error"]
        if getattr(error, "code", None) == "aborted":
            raise RuntimeError("Compaction cancelled")
        raise error
    return result["value"]


def _iso_to_ms(timestamp: str) -> int:
    """匹配 ``new Date(isoString).getTime()``。"""
    try:
        parsed = datetime.fromisoformat(timestamp)
    except ValueError:
        return 0
    return int(parsed.timestamp() * 1000)


# ============================================================================
# AgentSession Class
# ============================================================================


class AgentSessionCore(ABC):
    """会话状态、prompt 管线、事件扇出与模型管理。

    子类 ``AgentSession`` 补齐工具、扩展、压缩、重试与 bash 等子系统。
    """

    def __init__(self, config: AgentSessionConfig | None = None, **kwargs: Any) -> None:
        """初始化会话状态、订阅 agent 事件并构建运行时。"""
        opts: dict[str, Any] = dict(config or {})
        opts.update(kwargs)

        self.agent: Agent = opts["agent"]
        self.sessionManager: SessionManager = opts["sessionManager"]
        self.settingsManager: SettingsManager = opts["settingsManager"]

        self._scoped_models: list[dict[str, Any]] = opts.get("scopedModels") or []

        # Event subscription state
        self._unsubscribe_agent: Callable[[], None] | None = None
        self._event_listeners: list[AgentSessionEventListener] = []

        #: Tracks pending steering messages for UI display. Removed when delivered.
        self._steering_messages: list[str] = []
        #: Tracks pending follow-up messages for UI display. Removed when delivered.
        self._follow_up_messages: list[str] = []
        #: Messages queued to be included with the next user prompt as context ("asides").
        self._pending_next_turn_messages: list[CustomMessage] = []

        # Compaction state
        self._compaction_abort_controller: AbortController | None = None
        self._auto_compaction_abort_controller: AbortController | None = None
        self._overflow_recovery_attempted = False

        # Branch summarization state
        self._branch_summary_abort_controller: AbortController | None = None

        # Retry state
        self._retry_abort_controller: AbortController | None = None
        self._retry_attempt = 0
        self._run_aborted = False
        #: 每次 abort 递增；prompt 在 preflight 开始时捕获，用于阻止 abort 后仍启动回合。
        self._abort_generation = 0
        self._tools_state_bound = False
        self._cache_warm_task: asyncio.Task[None] | None = None
        self._tools_state_bound = False

        # Bash execution state
        self._bash_abort_controller: AbortController | None = None
        self._pending_bash_messages: list[BashExecutionMessage] = []

        # Extension system
        self._extension_runner: ExtensionRunner
        self._turn_index = 0

        self._resource_loader: ResourceLoader = opts["resourceLoader"]
        self._custom_tools: list[ToolDefinition] = opts.get("customTools") or []
        self._base_tool_definitions: dict[str, ToolDefinition] = {}
        self._cwd: str = opts["cwd"]
        self._extension_runner_ref: dict[str, Any] | None = opts.get(
            "extensionRunnerRef"
        )
        self._initial_active_tool_names: list[str] | None = opts.get(
            "initialActiveToolNames"
        )
        self._allowed_tool_names: list[str] | None = (
            list(opts["allowedToolNames"]) if opts.get("allowedToolNames") else None
        )
        self._excluded_tool_names: list[str] | None = (
            list(opts["excludedToolNames"]) if opts.get("excludedToolNames") else None
        )
        self._base_tools_override: dict[str, AgentTool] | None = opts.get(
            "baseToolsOverride"
        )
        self._session_start_event = cast(
            "SessionStartEvent",
            opts.get("sessionStartEvent")
            or {
                "type": "session_start",
                "reason": "startup",
                "previousSessionFile": None,
            },
        )
        self._extension_ui_context: ExtensionUIContext | None = None
        self._extension_mode: ExtensionMode = "print"
        self._extension_command_context_actions: (
            ExtensionCommandContextActions | None
        ) = None
        self._extension_abort_handler: Callable[[], Any] | None = None
        self._extension_shutdown_handler: ShutdownHandler | None = None
        self._extension_error_listener: ExtensionErrorListener | None = None
        self._extension_error_unsubscriber: Callable[[], None] | None = None

        # Model registry for API key resolution
        self._model_registry: ModelRegistry = opts["modelRegistry"]

        # Tool registry for extension getTools/setTools
        self._tool_registry: dict[str, AgentTool] = {}
        self._tool_definitions: dict[str, ToolDefinitionEntry] = {}
        self._tool_prompt_snippets: dict[str, str] = {}
        self._tool_prompt_guidelines: dict[str, list[str]] = {}

        # Base system prompt (without extension appends) - used to apply fresh appends each turn
        self._base_system_prompt = ""
        self._base_system_prompt_options: BuildSystemPromptOptions = {}

        # Track last assistant message for auto-compaction check
        self._last_assistant_message: Any = None

        # Always subscribe to agent events for internal handling
        # (session persistence, extensions, auto-compaction, retry logic)
        self._unsubscribe_agent = self.agent.subscribe(self._handle_agent_event)
        self._install_agent_tool_hooks()

        self._build_runtime(
            {
                "activeToolNames": self._initial_active_tool_names,
                "includeAllExtensionTools": True,
            }
        )

    # ------------------------------------------------------------------
    # Model registry / auth
    # ------------------------------------------------------------------

    @property
    def modelRegistry(self) -> ModelRegistry:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """用于 API key 解析与模型发现的 model registry。"""
        return self._model_registry

    async def _get_required_request_auth(self, model: Model) -> dict[str, Any]:
        result = await self._model_registry.get_api_key_and_headers(model)
        if not result.get("ok"):
            error = result.get("error") or ""
            if error.startswith("No API key found"):
                raise RuntimeError(format_no_api_key_found_message(model["provider"]))
            raise RuntimeError(error)
        if result.get("apiKey"):
            return {
                "apiKey": result["apiKey"],
                "headers": result.get("headers"),
                "env": result.get("env"),
            }

        is_o_auth = self._model_registry.is_using_o_auth(model)
        if is_o_auth:
            raise RuntimeError(
                f'Authentication failed for "{model["provider"]}". '
                "Credentials may have expired or network is unavailable. "
                f"Run '/login {model['provider']}' to re-authenticate."
            )
        raise RuntimeError(format_no_api_key_found_message(model["provider"]))

    async def _get_compaction_request_auth(self, model: Model) -> dict[str, Any]:
        if _uses_default_stream_fn(self.agent.stream_fn):
            return await self._get_required_request_auth(model)

        result = await self._model_registry.get_api_key_and_headers(model)
        if not result.get("ok"):
            return {}
        return {
            "apiKey": result.get("apiKey"),
            "headers": result.get("headers"),
            "env": result.get("env"),
        }

    # ------------------------------------------------------------------
    # Agent tool hooks
    # ------------------------------------------------------------------

    def _install_agent_tool_hooks(self) -> None:
        """在 Agent 实例上一次性安装工具钩子。

        回调在执行时读取 ``self._extension_runner``，因此扩展重载会替换新 runner 而无需重装钩子。
        扩展专用的工具包装器仍用于将注册工具的执行适配到扩展上下文。
        工具调用与工具结果拦截现改为在此处进行，而非包装器中。
        """

        async def before_tool_call(context: Any, signal: Any = None) -> Any:
            runner = self._extension_runner
            if not runner.has_handlers("tool_call"):
                return None

            tool_call = context["toolCall"]
            return await runner.emit_tool_call(
                {
                    "type": "tool_call",
                    "toolName": tool_call["name"],
                    "toolCallId": tool_call["id"],
                    "input": context["args"],
                }
            )

        async def after_tool_call(context: Any, signal: Any = None) -> Any:
            runner = self._extension_runner
            if not runner.has_handlers("tool_result"):
                return None

            tool_call = context["toolCall"]
            result = context["result"]
            is_error = context["isError"]
            hook_result = await runner.emit_tool_result(
                {
                    "type": "tool_result",
                    "toolName": tool_call["name"],
                    "toolCallId": tool_call["id"],
                    "input": context["args"],
                    "content": result.get("content"),
                    "details": result.get("details"),
                    "isError": is_error,
                }
            )

            if not hook_result:
                return None

            hook_is_error = hook_result.get("isError")
            return {
                "content": hook_result.get("content"),
                "details": hook_result.get("details"),
                "isError": is_error if hook_is_error is None else hook_is_error,
            }

        self.agent.add_tool_call_hooks(before_tool_call, after_tool_call)

    # =========================================================================
    # Event Subscription
    # =========================================================================

    def _emit(self, event: AgentSessionEvent) -> None:
        """向所有监听器派发事件。"""
        for listener in list(self._event_listeners):
            result = listener(event)
            if inspect.isawaitable(result):
                # An async listener's promise is not awaited.
                # listener's promise is not awaited, matching the source.
                _fire_and_forget(result)

    def _emit_queue_update(self) -> None:
        self._emit(
            {
                "type": "queue_update",
                "steering": list(self._steering_messages),
                "followUp": list(self._follow_up_messages),
            }
        )

    # ── 事件三步：扩展先看到（可改写）→ UI/RPC 看到 → 落盘 ──
    async def _handle_agent_event(self, event: AgentEvent, signal: Any = None) -> None:
        """agent 事件的内部处理器，供 subscribe 与 reconnect 共用。"""
        # AgentEvent 是多成员 TypedDict 联合；按 type 分派前统一当作动态事件读取。
        event_data = cast("dict[str, Any]", event)
        # When a user message starts, check if it's from either queue and remove it BEFORE emitting
        # This ensures the UI sees the updated queue state
        event_message = event_data.get("message") or {}
        if (
            event_data.get("type") == "message_start"
            and event_message.get("role") == "user"
        ):
            self._overflow_recovery_attempted = False
            message_text = self._get_user_message_text(event_message)
            if message_text:
                # Check steering queue first
                if message_text in self._steering_messages:
                    self._steering_messages.remove(message_text)
                    self._emit_queue_update()
                else:
                    # Check follow-up queue
                    if message_text in self._follow_up_messages:
                        self._follow_up_messages.remove(message_text)
                        self._emit_queue_update()

        # Emit to extensions first
        await self._emit_extension_event(event_data)

        # Notify all listeners
        if event_data.get("type") == "agent_end":
            event_with_retry = dict(event_data)
            event_with_retry["willRetry"] = self._will_retry_after_agent_end(event_data)
            self._emit(event_with_retry)
        else:
            self._emit(event_data)

        # Handle session persistence
        if event_data.get("type") == "message_end":
            message = event_data["message"]
            # Check if this is a custom message from extensions
            if message.get("role") == "custom":
                # Persist as CustomMessageEntry
                custom_message = cast("AgentCustomMessage", message)
                self.sessionManager.append_custom_message_entry(
                    custom_message["customType"],
                    custom_message["content"],
                    custom_message["display"],
                    custom_message.get("details"),
                )
            elif message.get("role") in ("user", "assistant", "toolResult"):
                # Regular LLM message - persist as SessionMessageEntry
                self.sessionManager.append_message(message)
            # Other message types (bashExecution, compactionSummary, branchSummary) are persisted elsewhere

            # Track assistant message for auto-compaction (checked on agent_end)
            if message.get("role") == "assistant":
                self._last_assistant_message = message

                assistant_msg = message
                if assistant_msg.get("stopReason") != "error":
                    self._overflow_recovery_attempted = False

                # Reset retry counter immediately on successful assistant response
                # This prevents accumulation across multiple LLM calls within a turn
                if (
                    assistant_msg.get("stopReason") != "error"
                    and self._retry_attempt > 0
                ):
                    self._emit(
                        {
                            "type": "auto_retry_end",
                            "success": True,
                            "attempt": self._retry_attempt,
                        }
                    )
                    self._retry_attempt = 0

    def _will_retry_after_agent_end(self, event: Any) -> bool:
        settings = self.settingsManager.get_retry_settings()
        if not settings["enabled"] or self._retry_attempt >= settings["maxRetries"]:
            return False

        messages = event.get("messages") or []
        for index in range(len(messages) - 1, -1, -1):
            message = messages[index]
            if message.get("role") == "assistant":
                return self._is_retryable_error(message)
        return False

    def _get_user_message_text(self, message: Any) -> str:
        """从消息中提取文本内容。"""
        if message.get("role") != "user":
            return ""
        content = message.get("content")
        if isinstance(content, str):
            return content
        if not content:
            return ""
        text_blocks = [block for block in content if block.get("type") == "text"]
        return "".join(block.get("text") or "" for block in text_blocks)

    def _find_last_assistant_message(self) -> dict[str, Any] | None:
        """在 agent 状态中查找最后一条 assistant 消息（含已中止的）。"""
        messages = self.agent.state.messages
        for index in range(len(messages) - 1, -1, -1):
            message = messages[index]
            if message.get("role") == "assistant":
                return cast("dict[str, Any]", message)
        return None

    def _replace_message_in_place(
        self, target: AgentMessage, replacement: AgentMessage
    ) -> None:
        # Agent-core stores the finalized message object in its state before emitting message_end.
        # SessionManager persistence happens later in _handleAgentEvent() with event.message.
        # Mutating this object in place keeps agent state, later turn/agent events, listeners,
        # and the eventual SessionManager.append_message(event.message) persistence in sync.
        if target is replacement:
            return

        # AgentMessage 是 TypedDict 联合，运行时就是可变的 dict。
        target_dict = cast("dict[str, Any]", target)
        target_dict.clear()
        target_dict.update(cast("dict[str, Any]", replacement))

    async def _emit_extension_event(self, event: dict[str, Any]) -> None:
        """基于 agent 事件派发扩展事件。"""
        event_type = event.get("type")
        if event_type == "agent_start":
            self._turn_index = 0
            await self._extension_runner.emit({"type": "agent_start"})
        elif event_type == "agent_end":
            await self._extension_runner.emit(
                {
                    "type": "agent_end",
                    "messages": cast("list[AgentMessage]", event.get("messages") or []),
                }
            )
        elif event_type == "agent_settled":
            await self._extension_runner.emit(
                {
                    "type": "agent_settled",
                    "aborted": bool(event.get("aborted")),
                }
            )
        elif event_type == "turn_start":
            turn_start_event: TurnStartEvent = {
                "type": "turn_start",
                "turnIndex": self._turn_index,
                "timestamp": now_ms(),
            }
            await self._extension_runner.emit(turn_start_event)
        elif event_type == "turn_end":
            turn_end_event: TurnEndEvent = {
                "type": "turn_end",
                "turnIndex": self._turn_index,
                "message": event["message"],
                "toolResults": cast("list[Any]", event.get("toolResults") or []),
            }
            await self._extension_runner.emit(turn_end_event)
            self._turn_index += 1
        elif event_type == "message_start":
            message_start_event: MessageStartEvent = {
                "type": "message_start",
                "message": event["message"],
            }
            await self._extension_runner.emit(message_start_event)
        elif event_type == "message_update":
            message_update_event: MessageUpdateEvent = {
                "type": "message_update",
                "message": event["message"],
                "assistantMessageEvent": cast(
                    "Any", event.get("assistantMessageEvent")
                ),
            }
            await self._extension_runner.emit(message_update_event)
        elif event_type == "message_end":
            message_end_event: MessageEndEvent = {
                "type": "message_end",
                "message": event["message"],
            }
            replacement = await self._extension_runner.emit_message_end(
                message_end_event
            )
            if replacement:
                self._replace_message_in_place(event["message"], replacement)
        elif event_type == "tool_execution_start":
            tool_execution_start_event = cast(
                "ToolExecutionStartEvent",
                cast(
                    Any,
                    {
                        "type": "tool_execution_start",
                        "toolCallId": event.get("toolCallId"),
                        "toolName": event.get("toolName"),
                        "args": event.get("args"),
                    },
                ),
            )
            await self._extension_runner.emit(tool_execution_start_event)
        elif event_type == "tool_execution_update":
            tool_execution_update_event = cast(
                "ToolExecutionUpdateEvent",
                cast(
                    Any,
                    {
                        "type": "tool_execution_update",
                        "toolCallId": event.get("toolCallId"),
                        "toolName": event.get("toolName"),
                        "args": event.get("args"),
                        "partialResult": event.get("partialResult"),
                    },
                ),
            )
            await self._extension_runner.emit(tool_execution_update_event)
        elif event_type == "tool_execution_end":
            tool_execution_end_event = cast(
                "ToolExecutionEndEvent",
                cast(
                    Any,
                    {
                        "type": "tool_execution_end",
                        "toolCallId": event.get("toolCallId"),
                        "toolName": event.get("toolName"),
                        "result": event.get("result"),
                        "isError": event.get("isError"),
                    },
                ),
            )
            await self._extension_runner.emit(tool_execution_end_event)

    def subscribe(self, listener: AgentSessionEventListener) -> Callable[[], None]:
        """订阅 agent 事件。

        会话持久化在内部处理（在 message_end 时保存消息）。
        可添加多个监听器。返回该监听器的取消订阅函数。
        """
        self._event_listeners.append(listener)

        # Return unsubscribe function for this specific listener
        def _unsubscribe() -> None:
            if listener in self._event_listeners:
                self._event_listeners.remove(listener)

        return _unsubscribe

    def _disconnect_from_agent(self) -> None:
        """临时断开 agent 事件。

        用户监听器会被保留，resubscribe() 后会再次接收事件。
        供需要暂停事件处理的内部操作使用。
        """
        if self._unsubscribe_agent:
            self._unsubscribe_agent()
            self._unsubscribe_agent = None

    def _reconnect_to_agent(self) -> None:
        """在 _disconnectFromAgent() 之后重新连接 agent 事件。

        保留所有现有监听器。
        """
        if self._unsubscribe_agent:
            return  # Already connected
        self._unsubscribe_agent = self.agent.subscribe(self._handle_agent_event)

    def dispose(self) -> None:
        """移除所有监听器并断开 agent。

        会话完全结束后调用。
        """
        self._cancel_cache_warm()
        try:
            self.abortRetry()
            self.abortCompaction()
            self.abortBranchSummary()
            self.abortBash()
            self.agent.abort()
        except Exception:  # noqa: BLE001, S110 - Dispose must succeed even if an abort hook throws.
            pass

        self._extension_runner.invalidate(
            "This extension ctx is stale after session replacement or reload. Do not use a captured seed or "
            "command ctx after ctx.newSession(), ctx.fork(), ctx.switchSession(), or ctx.reload(). For "
            "newSession, fork, and switchSession, move post-replacement work into withSession and use the ctx "
            "passed to withSession. For reload, do not use the old ctx after await ctx.reload()."
        )
        self._disconnect_from_agent()
        self._event_listeners = []
        cleanup_session_resources(self.session_id)

    # =========================================================================
    # Read-only State Access
    # =========================================================================

    @property
    def state(self) -> AgentState:
        """完整的 agent 状态。"""
        return self.agent.state

    @property
    def model(self) -> Model | None:
        """当前模型（若尚未选择则为 None）。"""
        return self.agent.state.model

    @property
    def thinking_level(self) -> ThinkingLevel:
        """当前思考级别。"""
        return self.agent.state.thinking_level

    @property
    def isStreaming(self) -> bool:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """agent 是否正在流式输出响应。"""
        return self.agent.state.is_streaming

    @property
    def system_prompt(self) -> str:
        """当前生效的系统提示词（含每轮扩展修改）。"""
        return self.agent.state.system_prompt

    @property
    def retryAttempt(self) -> int:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """当前重试次数（未重试为 0）。"""
        return self._retry_attempt

    def getActiveToolNames(self) -> list[str]:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """获取当前激活工具的名称。

        返回 agent 当前设置的工具名称。
        """
        return [tool.name for tool in self.agent.state.tools]

    def getAllTools(self) -> list[ToolInfo]:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """获取所有配置工具的名称、描述、参数 schema、提示指南与来源元数据。"""
        tools: list[ToolInfo] = []
        for entry in self._tool_definitions.values():
            definition = entry["definition"]
            info = ToolInfo(
                name=definition.get("name") or "",
                description=definition.get("description") or "",
                parameters=definition.get("parameters"),
                sourceInfo=entry["sourceInfo"],
            )
            guidelines = definition.get("promptGuidelines")
            if guidelines:
                info["promptGuidelines"] = guidelines
            tools.append(info)
        return tools

    def getToolDefinition(self, name: str) -> ToolDefinition | None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """按名称返回已注册的工具定义。"""
        entry = self._tool_definitions.get(name)
        return entry["definition"] if entry else None

    def setActiveToolsByName(self, toolNames: list[str]) -> None:  # noqa: N802, N803 - AgentSession 公共 API/待全仓同步
        """按名称设置激活工具。

        仅注册表中的工具可被启用；未知工具名会被忽略。
        同时重建系统提示词以反映新工具集。
        变更在下一轮 agent turn 生效。
        """
        tools: list[AgentTool] = []
        valid_tool_names: list[str] = []
        for name in toolNames:
            tool = self._tool_registry.get(name)
            if tool is not None:
                tools.append(tool)
                valid_tool_names.append(name)
        self.agent.set_tools(tools)

        # Rebuild base system prompt with new tool set
        self._base_system_prompt = self._rebuild_system_prompt(valid_tool_names)
        self.agent.set_system_prompt(self._base_system_prompt)
        if getattr(self, "_tools_state_bound", False):
            self.sessionManager.append_tools_change(valid_tool_names)

    @property
    def isCompacting(self) -> bool:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """压缩或分支摘要是否正在运行。"""
        return (
            self._auto_compaction_abort_controller is not None
            or self._compaction_abort_controller is not None
            or self._branch_summary_abort_controller is not None
        )

    @property
    def messages(self) -> list[AgentMessage]:
        """所有消息，含 BashExecutionMessage 等自定义类型。"""
        return self.agent.state.messages

    @property
    def steeringMode(self) -> QueueMode:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """当前 steering 模式。"""
        return self.agent.steering_mode

    @property
    def followUpMode(self) -> QueueMode:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """当前 follow-up 模式。"""
        return self.agent.follow_up_mode

    @property
    def sessionFile(self) -> str | None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """当前会话文件路径；会话禁用时为 None。"""
        return self.sessionManager.get_session_file()

    @property
    def session_id(self) -> str:
        """当前会话 ID。"""
        return self.sessionManager.get_session_id()

    @property
    def session_name(self) -> str | None:
        """当前会话显示名（若已设置）。"""
        return self.sessionManager.get_session_name()

    @property
    def scopedModels(self) -> list[dict[str, Any]]:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """用于循环的 scoped 模型（来自 --models 标志）。"""
        return self._scoped_models

    def setScopedModels(self, scopedModels: list[dict[str, Any]]) -> None:  # noqa: N802, N803 - AgentSession 公共 API/待全仓同步
        """更新用于循环的 scoped 模型。"""
        self._scoped_models = scopedModels

    @property
    def promptTemplates(self) -> list[PromptTemplate]:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """基于文件的提示词模板。"""
        return self._resource_loader.get_prompts()["prompts"]

    def _normalize_prompt_snippet(self, text: str | None) -> str | None:
        if not text:
            return None
        one_line = re.sub(r"\s+", " ", re.sub(r"[\r\n]+", " ", text)).strip()
        return one_line if len(one_line) > 0 else None

    def _normalize_prompt_guidelines(self, guidelines: list[str] | None) -> list[str]:
        if not guidelines:
            return []

        unique: dict[str, None] = {}
        for guideline in guidelines:
            normalized = guideline.strip()
            if len(normalized) > 0:
                unique[normalized] = None
        return list(unique)

    def _rebuild_system_prompt(self, toolNames: list[str]) -> str:  # noqa: N802, N803 - AgentSession 公共 API/待全仓同步
        valid_tool_names = [name for name in toolNames if name in self._tool_registry]
        tool_snippets: dict[str, str] = {}
        prompt_guidelines: list[str] = []
        for name in valid_tool_names:
            snippet = self._tool_prompt_snippets.get(name)
            if snippet:
                tool_snippets[name] = snippet

            tool_guidelines = self._tool_prompt_guidelines.get(name)
            if tool_guidelines:
                prompt_guidelines.extend(tool_guidelines)

        loader_system_prompt = self._resource_loader.get_system_prompt()
        loader_append_system_prompt = self._resource_loader.get_append_system_prompt()
        append_system_prompt = (
            "\n\n".join(loader_append_system_prompt)
            if loader_append_system_prompt
            else None
        )
        loaded_skills = self._resource_loader.get_skills()["skills"]
        loaded_context_files = self._resource_loader.get_agents_files()["agentsFiles"]

        self._base_system_prompt_options = {
            "cwd": self._cwd,
            "skills": loaded_skills,
            "contextFiles": loaded_context_files,
            "customPrompt": loader_system_prompt,
            "appendSystemPrompt": append_system_prompt,
            "selectedTools": valid_tool_names,
            "toolSnippets": tool_snippets,
            "promptGuidelines": prompt_guidelines,
        }
        return build_system_prompt(self._base_system_prompt_options)

    # =========================================================================
    # Prompting
    # =========================================================================

    async def _run_agent_prompt(
        self,
        messages: AgentMessage | list[AgentMessage],
        start_generation: int | None = None,
    ) -> None:
        self._cancel_cache_warm()
        # preflight 期间被 abort 时，abort 已经返回；这里不再启动新的 agent 回合。
        self._run_aborted = (
            start_generation is not None and start_generation != self._abort_generation
        )
        try:
            if not self._run_aborted:
                await self.agent.prompt(messages)
                while not self._run_aborted and await self._handle_post_agent_run(
                    start_generation
                ):
                    if self._run_aborted:
                        break
                    await self.agent.continue_()
        finally:
            self._flush_pending_bash_messages()
            settled = {"type": "agent_settled", "aborted": self._run_aborted}
            await self._emit_extension_event(settled)
            self._emit(settled)
            self._schedule_cache_warm()

    def _cancel_cache_warm(self) -> None:
        task = self._cache_warm_task
        self._cache_warm_task = None
        if task is not None and not task.done():
            task.cancel()

    def _cache_warm_delay(self, model: Any) -> float | None:
        lifetime = cache_lifetime_seconds(model)
        if lifetime is None:
            return None
        delay = min(1800.0, max(1.0, lifetime * 0.8))
        tokens = estimate_messages_tokens(self.messages)
        cost = model.get("cost") or {}
        avoided = (
            tokens
            * (float(cost.get("input") or 0) - float(cost.get("cacheRead") or 0))
            / 1_000_000
        )
        if not should_warm_cache(model, delay, avoided):
            return None
        return delay

    def _schedule_cache_warm(self) -> None:
        if self.settingsManager.get_cache_warming() == "off":
            return
        model = self.model
        if not model:
            return
        delay = self._cache_warm_delay(model)
        if delay is None:
            return
        self._cancel_cache_warm()
        self._cache_warm_task = asyncio.create_task(self._warm_cache_after(delay))

    async def _warm_cache_after(self, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            await self._warm_cache_now()
        except asyncio.CancelledError:
            return
        except Exception:  # noqa: BLE001, S110
            return
        finally:
            self._cache_warm_task = None

    async def _warm_cache_now(self) -> None:
        model = self.model
        if model is None or self.isStreaming:
            return
        messages = list(self.agent.convert_to_llm(self.agent.state.messages))
        messages.append(
            {
                "role": "user",
                "content": [{"type": "text", "text": "."}],
                "timestamp": now_ms(),
            }
        )
        auth = await self.modelRegistry.get_api_key_and_headers(model)
        if not auth.get("ok"):
            return
        models = _CompactionModels(
            auth.get("apiKey"),
            auth.get("headers"),
            auth.get("env"),
            self.agent.stream_fn,
        )
        response = await models.complete_simple(
            model,
            {
                "systemPrompt": self.agent.state.system_prompt,
                "messages": messages,
                "tools": [
                    {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    }
                    for tool in self.agent.state.tools
                ],
            },
            {"maxTokens": 1},
        )
        usage = response.get("usage")
        if usage:
            self.sessionManager.append_usage(
                "cache_warm",
                str(model.get("provider") or ""),
                str(model.get("id") or ""),
                usage,
            )

    async def _handle_post_agent_run(self, start_generation: int | None = None) -> bool:
        if start_generation is not None and start_generation != self._abort_generation:
            return False
        msg = self._last_assistant_message
        self._last_assistant_message = None
        if not msg:
            return False

        if self._is_retryable_error(msg) and await self._prepare_retry(msg):
            return True

        if msg.get("stopReason") == "error" and self._retry_attempt > 0:
            self._emit(
                {
                    "type": "auto_retry_end",
                    "success": False,
                    "attempt": self._retry_attempt,
                    "finalError": msg.get("errorMessage"),
                }
            )
            self._retry_attempt = 0

        if await self._check_compaction(msg, start_generation=start_generation):
            return True

        # The agent loop drains both queues before emitting agent_end. Any messages
        # here were queued by agent_end extension handlers and need a continuation.
        return self.agent.has_queued_messages()

    # ── 一次用户输入的完整处理：前置检查 → 组装消息 → 启动回合 ──
    # 详见 docs/（若无）；整体顺序：
    #   1. 扩展命令 (/xxx)
    #   2. input 钩子（handled/transform）
    #   3. skill/template 展开
    #   4. streaming 时入队（steer/followUp）
    #   5. 模型与凭据校验
    #   6. 发送前 compaction 检查
    #   7. 组装消息数组 + before_agent_start 钩子
    #   8. _run_agent_prompt → agent.prompt
    async def prompt(self, text: str, options: PromptOptions | None = None) -> None:
        """向 agent 发送提示词。

        - 即使在流式输出期间，也立即处理扩展命令（通过 seed.registerCommand 注册）
        - 默认展开基于文件的提示词模板
        - 流式输出期间，依据 streamingBehavior 选项通过 steer() 或 followUp() 排队
        - 非流式时校验模型与 API key

        若正在流式输出且未指定 streamingBehavior，或未选择模型/无可用 API key（非流式时），
        抛出 ``RuntimeError``。
        """
        options = options or {}
        expand_prompt_templates = options.get("expandPromptTemplates")  # noqa: N806 - AgentSession 公共 API/待全仓同步
        if expand_prompt_templates is None:
            expand_prompt_templates = True
        preflight_result = options.get("preflightResult")  # noqa: N806 - AgentSession 公共 API/待全仓同步
        messages: list[AgentMessage] | None = None
        # 捕获 preflight 前的 abort 代数；任何 await 期间发生 abort，都不再启动回合。
        start_generation = self._abort_generation

        try:
            # Handle extension commands first (execute immediately, even during streaming)
            # Extension commands manage their own LLM interaction via seed.sendMessage()
            if expand_prompt_templates and text.startswith("/"):
                handled = await self._try_execute_extension_command(text)
                if handled:
                    # Extension command executed, no prompt to send
                    if preflight_result:
                        preflight_result(True)
                    return

            # Emit input event for extension interception (before skill/template expansion)
            current_text = text
            current_images = options.get("images")
            if self._extension_runner.has_handlers("input"):
                input_result = await self._extension_runner.emit_input(
                    current_text,
                    current_images,
                    options.get("source") or "interactive",
                    options.get("streamingBehavior") if self.isStreaming else None,
                )
                if input_result.get("action") == "handled":
                    if preflight_result:
                        preflight_result(True)
                    return
                if input_result.get("action") == "transform":
                    current_text = input_result["text"]
                    if input_result.get("images") is not None:
                        current_images = input_result["images"]

            # Expand skill commands (/skill:name args) and prompt templates (/template args)
            expanded_text = current_text
            if expand_prompt_templates:
                expanded_text = self._expand_skill_command(expanded_text)
                expanded_text = expand_prompt_template(
                    expanded_text, list(self.promptTemplates)
                )

            # If streaming, queue via steer() or followUp() based on option
            if self.isStreaming:
                if not options.get("streamingBehavior"):
                    raise RuntimeError(
                        "Agent is already processing. Specify streamingBehavior ('steer' or 'followUp') "
                        "to queue the message."
                    )
                if options["streamingBehavior"] == "followUp":
                    await self._queue_follow_up(expanded_text, current_images)
                else:
                    await self._queue_steer(expanded_text, current_images)
                if preflight_result:
                    preflight_result(True)
                return

            # Flush any pending bash messages before the new prompt
            self._flush_pending_bash_messages()

            # Validate model
            if not self.model:
                raise RuntimeError(format_no_model_selected_message())

            if not self._model_registry.has_configured_auth(self.model):
                is_o_auth = self._model_registry.is_using_o_auth(self.model)
                if is_o_auth:
                    raise RuntimeError(
                        f'Authentication failed for "{self.model["provider"]}". '
                        "Credentials may have expired or network is unavailable. "
                        f"Run '/login {self.model['provider']}' to re-authenticate."
                    )
                raise RuntimeError(
                    format_no_api_key_found_message(self.model["provider"])
                )

            # Check if we need to compact before sending (catches aborted responses)
            last_assistant = self._find_last_assistant_message()
            if (
                start_generation == self._abort_generation
                and last_assistant
                and await self._check_compaction(
                    last_assistant, False, start_generation
                )
            ):
                try:
                    if start_generation == self._abort_generation:
                        await self.agent.continue_()
                    while (
                        start_generation == self._abort_generation
                        and await self._handle_post_agent_run(start_generation)
                    ):
                        if start_generation != self._abort_generation:
                            break
                        await self.agent.continue_()
                finally:
                    self._flush_pending_bash_messages()

            # Build messages array (custom message if any, then user message)
            messages = []

            # Add user message
            user_content: list[TextContent | ImageContent] = [
                {"type": "text", "text": expanded_text}
            ]
            if current_images:
                user_content.extend(current_images)
            messages.append(
                {
                    "role": "user",
                    "content": user_content,
                    "timestamp": now_ms(),
                }
            )

            # Inject any pending "nextTurn" messages as context alongside the user message
            for msg in self._pending_next_turn_messages:
                messages.append(msg)
            self._pending_next_turn_messages = []

            # Emit before_agent_start extension event
            result = await self._extension_runner.emit_before_agent_start(
                expanded_text,
                current_images,
                self._base_system_prompt,
                self._base_system_prompt_options,
            )
            # Add all custom messages from extensions
            extension_messages = result.get("messages") if result else None
            if extension_messages:
                for msg in extension_messages:
                    messages.append(
                        {
                            "role": "custom",
                            "customType": msg.get("customType"),
                            "content": msg.get("content"),
                            "display": msg.get("display"),
                            "details": msg.get("details"),
                            "timestamp": now_ms(),
                        }
                    )
            # Apply extension-modified system prompt, or reset to base
            extension_system_prompt = result.get("systemPrompt") if result else None
            if extension_system_prompt:
                self.agent.set_system_prompt(extension_system_prompt)
            else:
                # Ensure we're using the base prompt (in case previous turn had modifications)
                self.agent.set_system_prompt(self._base_system_prompt)
        except Exception:
            if preflight_result:
                preflight_result(False)
            raise

        if messages is None:
            return

        if preflight_result:
            preflight_result(True)
        await self._run_agent_prompt(messages, start_generation)

    async def _try_execute_extension_command(self, text: str) -> bool:
        """尝试执行扩展命令。找到并执行时返回 True。"""
        # Parse command name and args
        space_index = text.find(" ")
        command_name = text[1:] if space_index == -1 else text[1:space_index]
        args = "" if space_index == -1 else text[space_index + 1 :]

        command = self._extension_runner.get_command(command_name)
        if not command:
            return False

        # Get command context from extension runner (includes session control methods)
        ctx = self._extension_runner.create_command_context()

        try:
            await maybe_await(command["handler"](args, ctx))
            return True
        except Exception as error:  # noqa: BLE001 - 扩展命令异常经 extension runner 上报
            # Emit error via extension runner
            self._extension_runner.emit_error(
                {
                    "extensionPath": f"command:{command_name}",
                    "event": "command",
                    "error": str(error),
                }
            )
            return True

    def _expand_skill_command(self, text: str) -> str:
        """展开技能命令（/skill:name args）为其完整内容。

        返回展开后的文本；若非技能命令或未找到技能则返回原文。
        文件读取失败时通过 extension runner 上报错误。
        """
        if not text.startswith("/skill:"):
            return text

        space_index = text.find(" ")
        skill_name = text[7:] if space_index == -1 else text[7:space_index]
        args = "" if space_index == -1 else text[space_index + 1 :].strip()

        skill = next(
            (
                s
                for s in self._resource_loader.get_skills()["skills"]
                if s.get("name") == skill_name
            ),
            None,
        )
        if not skill:
            return text  # Unknown skill, pass through

        try:
            content = Path(skill["filePath"]).read_text(encoding="utf-8")
            body = strip_frontmatter(content).strip()
            skill_block = (
                f'<skill name="{skill["name"]}" location="{skill["filePath"]}">\n'
                f"References are relative to {skill['baseDir']}.\n\n{body}\n</skill>"
            )
            return f"{skill_block}\n\n{args}" if args else skill_block
        except Exception as error:  # noqa: BLE001 - skill 展开异常经 extension runner 上报
            # Emit error like extension commands do
            self._extension_runner.emit_error(
                {
                    "extensionPath": skill["filePath"],
                    "event": "skill_expansion",
                    "error": str(error),
                }
            )
            return text  # Return original on error

    async def steer(self, text: str, images: list[ImageContent] | None = None) -> None:
        """agent 运行时排队一条 steering 消息。

        在当前 assistant turn 完成工具调用之后、下一次 LLM 调用之前投递。
        展开技能命令与提示词模板；扩展命令会报错。
        """
        # Check for extension commands (cannot be queued)
        if text.startswith("/"):
            self._throw_if_extension_command(text)

        # Expand skill commands and prompt templates
        expanded_text = self._expand_skill_command(text)
        expanded_text = expand_prompt_template(
            expanded_text, list(self.promptTemplates)
        )

        await self._queue_steer(expanded_text, images)

    async def followUp(  # noqa: N802 - AgentSession 公共 API/待全仓同步
        self, text: str, images: list[ImageContent] | None = None
    ) -> None:
        """排队一条 follow-up 消息，在 agent 结束后处理。

        仅当 agent 无更多工具调用或 steering 消息时投递。
        展开技能命令与提示词模板；扩展命令会报错。
        """
        # Check for extension commands (cannot be queued)
        if text.startswith("/"):
            self._throw_if_extension_command(text)

        # Expand skill commands and prompt templates
        expanded_text = self._expand_skill_command(text)
        expanded_text = expand_prompt_template(
            expanded_text, list(self.promptTemplates)
        )

        await self._queue_follow_up(expanded_text, images)

    async def _queue_steer(
        self, text: str, images: list[ImageContent] | None = None
    ) -> None:
        """内部：排队一条 steering 消息（已展开，不做扩展命令检查）。"""
        # 显示列表只匹配文本；纯图片消息没有文本可移除，记录空串会让计数永久残留。
        if text:
            self._steering_messages.append(text)
            self._emit_queue_update()
        content: list[TextContent | ImageContent] = [{"type": "text", "text": text}]
        if images:
            content.extend(images)
        self.agent.steer(
            {
                "role": "user",
                "content": content,
                "timestamp": now_ms(),
            }
        )

    async def _queue_follow_up(
        self, text: str, images: list[ImageContent] | None = None
    ) -> None:
        """内部：排队一条 follow-up 消息（已展开，不做扩展命令检查）。"""
        # 与 steering 相同：只记录可匹配的文本，避免纯图片消息留下空串。
        if text:
            self._follow_up_messages.append(text)
            self._emit_queue_update()
        content: list[TextContent | ImageContent] = [{"type": "text", "text": text}]
        if images:
            content.extend(images)
        self.agent.follow_up(
            {
                "role": "user",
                "content": content,
                "timestamp": now_ms(),
            }
        )

    def _throw_if_extension_command(self, text: str) -> None:
        """若文本为扩展命令则抛出错误。"""
        space_index = text.find(" ")
        command_name = text[1:] if space_index == -1 else text[1:space_index]
        command = self._extension_runner.get_command(command_name)

        if command:
            raise RuntimeError(
                f'Extension command "/{command_name}" cannot be queued. Use prompt() or execute the command '
                "when not streaming."
            )

    async def sendCustomMessage(  # noqa: N802 - AgentSession 公共 API/待全仓同步
        self,
        message: dict[str, Any],
        options: dict[str, Any] | None = None,
    ) -> None:
        """向会话发送自定义消息，创建 CustomMessageEntry。

        处理三种情况：

        - 流式输出：排队消息，循环拉取时处理
        - 非流式 + triggerTurn：追加到 state/session，启动新 turn
        - 非流式 + 无 trigger：追加到 state/session，不启动 turn

        ``options.triggerTurn``：为真且非流式时触发新 LLM turn。
        ``options.deliverAs``：投递模式："steer"、"followUp" 或 "nextTurn"。
        """
        options = options or {}
        start_generation = self._abort_generation
        app_message = cast(
            AgentCustomMessage,
            {
                "role": "custom",
                "customType": message.get("customType"),
                "content": message.get("content"),
                "display": message.get("display"),
                "details": message.get("details"),
                "timestamp": now_ms(),
            },
        )
        if options.get("deliverAs") == "nextTurn":
            self._pending_next_turn_messages.append(cast(Any, app_message))
        elif self.isStreaming:
            if options.get("deliverAs") == "followUp":
                self.agent.follow_up(app_message)
            else:
                self.agent.steer(app_message)
        elif options.get("triggerTurn"):
            await self._run_agent_prompt(app_message, start_generation)
        else:
            self.agent.append_message(app_message)
            self.sessionManager.append_custom_message_entry(
                message["customType"],
                message["content"],
                message["display"],
                message.get("details"),
            )
            self._emit({"type": "message_start", "message": app_message})
            self._emit({"type": "message_end", "message": app_message})

    async def sendUserMessage(  # noqa: N802 - AgentSession 公共 API/待全仓同步
        self,
        content: str | list[TextContent | ImageContent],
        options: dict[str, Any] | None = None,
    ) -> None:
        """向 agent 发送用户消息，总是触发 turn。

        agent 流式输出时，用 deliverAs 指定排队方式。
        """
        options = options or {}
        # Normalize content to text string + optional images
        text: str
        images: list[ImageContent] | None = None

        if isinstance(content, str):
            text = content
        else:
            text_parts: list[str] = []
            images = []
            for part in content:
                if part.get("type") == "text":
                    text_parts.append(part.get("text") or "")
                else:
                    images.append(cast("ImageContent", part))
            text = "\n".join(text_parts)
            if len(images) == 0:
                images = None

        # Use prompt() with expandPromptTemplates: false to skip command handling and template expansion
        await self.prompt(
            text,
            {
                "expandPromptTemplates": False,
                "streamingBehavior": options.get("deliverAs"),
                "images": images,
                "source": "extension",
            },
        )

    def clearQueue(self) -> dict[str, list[str]]:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """清空所有排队消息并返回它们。

        用户中止时用于恢复到编辑器。
        """
        steering = list(self._steering_messages)
        follow_up = list(self._follow_up_messages)
        self._steering_messages = []
        self._follow_up_messages = []
        self.agent.clear_all_queues()
        self._emit_queue_update()
        return {"steering": steering, "followUp": follow_up}

    @property
    def pendingMessageCount(self) -> int:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """待处理消息数（含 steering 与 follow-up）。"""
        return len(self._steering_messages) + len(self._follow_up_messages)

    def getSteeringMessages(self) -> list[str]:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """获取待处理 steering 消息（只读）。"""
        return self._steering_messages

    def getFollowUpMessages(self) -> list[str]:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """获取待处理 follow-up 消息（只读）。"""
        return self._follow_up_messages

    @property
    def resourceLoader(self) -> ResourceLoader:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """返回运行时资源加载器。"""
        return self._resource_loader

    async def abort(self) -> None:
        """中止当前操作并等待 agent 空闲。"""
        self._abort_generation += 1
        self._run_aborted = True
        self.abortRetry()
        self.abortCompaction()
        self.agent.abort()
        await self.agent.wait_for_idle()

    # =========================================================================
    # Model Management
    # =========================================================================

    async def _emit_model_select(
        self,
        next_model: Model,
        previous_model: Model | None,
        source: ModelSelectSource,
    ) -> None:
        if models_are_equal(previous_model, next_model):
            return
        await self._extension_runner.emit(
            {
                "type": "model_select",
                "model": next_model,
                "previousModel": previous_model,
                "source": source,
            }
        )

    async def setModel(self, model: Model) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """直接设置模型。

        校验 auth 已配置，保存到会话与设置。

        未为模型配置 auth 时抛出 ``RuntimeError``。
        """
        if not self._model_registry.has_configured_auth(model):
            raise RuntimeError(f"No API key for {model['provider']}/{model['id']}")

        previous_model = self.model
        thinking_level = self._get_thinking_level_for_model_switch()
        self.agent.set_model(model)
        self.sessionManager.append_model_change(model["provider"], model["id"])
        self.settingsManager.set_default_model_and_provider(
            model["provider"], model["id"]
        )

        # Re-clamp thinking level for new model's capabilities
        self.setThinkingLevel(thinking_level)

        await self._emit_model_select(model, previous_model, "set")

    async def cycleModel(self, direction: str = "forward") -> ModelCycleResult | None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """循环切换到上一个/下一个模型。

        若有 scoped 模型（来自 --models 标志）则使用，否则使用所有可用模型。
        返回新模型信息；仅一个可用模型时返回 None。
        """
        if len(self._scoped_models) > 0:
            return await self._cycle_scoped_model(direction)
        return await self._cycle_available_model(direction)

    async def _cycle_scoped_model(self, direction: str) -> ModelCycleResult | None:
        scoped_models = [
            scoped
            for scoped in self._scoped_models
            if self._model_registry.has_configured_auth(scoped["model"])
        ]
        if len(scoped_models) <= 1:
            return None

        current_model = self.model
        current_index = next(
            (
                index
                for index, sm in enumerate(scoped_models)
                if models_are_equal(sm["model"], current_model)
            ),
            -1,
        )

        if current_index == -1:
            current_index = 0
        length = len(scoped_models)
        next_index = (
            (current_index + 1) % length
            if direction == "forward"
            else (current_index - 1 + length) % length
        )
        next_model = scoped_models[next_index]
        thinking_level = self._get_thinking_level_for_model_switch(
            next_model.get("thinkingLevel")
        )

        # Apply model
        self.agent.set_model(next_model["model"])
        self.sessionManager.append_model_change(
            next_model["model"]["provider"], next_model["model"]["id"]
        )
        self.settingsManager.set_default_model_and_provider(
            next_model["model"]["provider"], next_model["model"]["id"]
        )

        # Apply thinking level.
        # - Explicit scoped model thinking level overrides current session level
        # - Undefined scoped model thinking level inherits the current session preference
        # setThinkingLevel clamps to model capabilities.
        self.setThinkingLevel(thinking_level)

        await self._emit_model_select(next_model["model"], current_model, "cycle")

        return {
            "model": next_model["model"],
            "thinkingLevel": self.thinking_level,
            "isScoped": True,
        }

    async def _cycle_available_model(self, direction: str) -> ModelCycleResult | None:
        available_models = await maybe_await(self._model_registry.get_available())
        if len(available_models) <= 1:
            return None

        current_model = self.model
        current_index = next(
            (
                index
                for index, m in enumerate(available_models)
                if models_are_equal(m, current_model)
            ),
            -1,
        )

        if current_index == -1:
            current_index = 0
        length = len(available_models)
        next_index = (
            (current_index + 1) % length
            if direction == "forward"
            else (current_index - 1 + length) % length
        )
        next_model = available_models[next_index]

        thinking_level = self._get_thinking_level_for_model_switch()
        self.agent.set_model(next_model)
        self.sessionManager.append_model_change(
            next_model["provider"], next_model["id"]
        )
        self.settingsManager.set_default_model_and_provider(
            next_model["provider"], next_model["id"]
        )

        # Re-clamp thinking level for new model's capabilities
        self.setThinkingLevel(thinking_level)

        await self._emit_model_select(next_model, current_model, "cycle")

        return {
            "model": next_model,
            "thinkingLevel": self.thinking_level,
            "isScoped": False,
        }

    # =========================================================================
    # Thinking Level Management
    # =========================================================================

    def setThinkingLevel(self, level: ThinkingLevel) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """设置思考级别。

        根据可用思考级别限制到模型能力。
        仅在级别实际变化时保存到会话与设置。
        """
        available_levels = self.getAvailableThinkingLevels()
        effective_level = (
            level
            if level in available_levels
            else self._clamp_thinking_level(level, available_levels)
        )

        # Only persist if actually changing
        previous_level = self.agent.state.thinking_level
        is_changing = effective_level != previous_level

        self.agent.set_thinking_level(effective_level)

        if is_changing:
            self.sessionManager.append_thinking_level_change(effective_level)
            if self.supportsThinking() or effective_level != "off":
                self.settingsManager.set_default_thinking_level(effective_level)
            self._emit({"type": "thinking_level_changed", "level": effective_level})
            _fire_and_forget(
                self._extension_runner.emit(
                    {
                        "type": "thinking_level_select",
                        "level": effective_level,
                        "previousLevel": previous_level,
                    }
                )
            )

    def cycleThinkingLevel(self) -> ThinkingLevel | None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """循环切换到下一思考级别。

        返回新级别；模型不支持思考时返回 None。
        """
        if not self.supportsThinking():
            return None

        levels = self.getAvailableThinkingLevels()
        current_index = (
            levels.index(self.thinking_level) if self.thinking_level in levels else -1
        )
        next_index = (current_index + 1) % len(levels)
        next_level = levels[next_index]

        self.setThinkingLevel(next_level)
        return next_level

    def getAvailableThinkingLevels(self) -> list[ThinkingLevel]:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """获取当前模型的可用思考级别。

        provider 会在内部限制到具体模型支持的范围。
        """
        if not self.model:
            return THINKING_LEVELS
        return list(get_supported_thinking_levels(self.model))  # type: ignore[arg-type]

    def supportsThinking(self) -> bool:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """检查当前模型是否支持思考/推理。"""
        return bool(self.model and self.model.get("reasoning"))

    def _get_thinking_level_for_model_switch(
        self,
        explicit_level: ThinkingLevel | None = None,
    ) -> ThinkingLevel:
        if explicit_level is not None:
            return explicit_level
        if not self.supportsThinking():
            return cast(
                "ThinkingLevel",
                self.settingsManager.get_default_thinking_level()
                or DEFAULT_THINKING_LEVEL,
            )
        return self.thinking_level

    def _clamp_thinking_level(
        self,
        level: ThinkingLevel,
        _available_levels: list[ThinkingLevel],
    ) -> ThinkingLevel:
        return clamp_thinking_level(self.model, level) if self.model else "off"  # type: ignore[arg-type,return-value]

    # =========================================================================
    # Queue Mode Management
    # =========================================================================

    def syncQueueModesFromSettings(self) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """把设置中的队列模式同步到 agent。"""
        self.agent.steering_mode = self.settingsManager.get_steering_mode()
        self.agent.follow_up_mode = self.settingsManager.get_follow_up_mode()

    def setSteeringMode(self, mode: QueueMode) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """设置 steering 消息模式。

        保存到设置。
        """
        self.agent.steering_mode = mode
        self.settingsManager.set_steering_mode(mode)

    def setFollowUpMode(self, mode: QueueMode) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """设置 follow-up 消息模式。

        保存到设置。
        """
        self.agent.follow_up_mode = mode
        self.settingsManager.set_follow_up_mode(mode)

    # =========================================================================
    # Compaction
    # =========================================================================

    @abstractmethod
    def _build_runtime(self, options: dict[str, Any]) -> None:
        raise NotImplementedError

    @abstractmethod
    def _is_retryable_error(self, message: dict[str, Any]) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def _prepare_retry(self, message: dict[str, Any]) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def _check_compaction(
        self,
        assistant_message: dict[str, Any],
        skip_aborted_check: bool = True,
        start_generation: int | None = None,
    ) -> bool:
        raise NotImplementedError

    @abstractmethod
    def abortCompaction(self) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        raise NotImplementedError

    @abstractmethod
    def abortBranchSummary(self) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        raise NotImplementedError

    @abstractmethod
    def abortRetry(self) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        raise NotImplementedError

    @abstractmethod
    def abortBash(self) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        raise NotImplementedError

    @abstractmethod
    def _flush_pending_bash_messages(self) -> None:
        raise NotImplementedError

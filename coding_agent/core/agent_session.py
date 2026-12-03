"""应用会话：组合 agent 循环、工具、扩展与会话存储。"""

import asyncio
import inspect
import json
import os
import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast

from agent.abort import AbortController
from agent.agent import Agent
from agent.agent_loop import default_stream_fn as agent_default_stream_fn
from agent.harness.compaction import (
    CompactionResult,
    CompactionSettings,
    calculate_context_tokens,
    collect_entries_for_branch_summary,
    compact,
    estimate_context_tokens,
    estimate_tokens,
    generate_branch_summary,
    prepare_compaction,
    should_compact,
)
from agent.harness.session import (
    CURRENT_SESSION_VERSION,
    SessionManager,
    get_latest_compaction_entry,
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
from agent.utils import iso_now, maybe_await, now_ms, spawn
from ai.model.models_thinking import (
    clamp_thinking_level,
    get_supported_thinking_levels,
    models_are_equal,
)
from ai.providers.model_schema import MODEL_THINKING_LEVELS
from ai.session_resources import cleanup_session_resources
from ai.types import (
    AssistantMessage,
    ImageContent,
    Model,
    SimpleStreamOptions,
    TextContent,
)
from ai.utils.overflow import is_context_overflow
from coding_agent.utils.frontmatter import strip_frontmatter

from ..config import DEFAULT_THINKING_LEVEL
from ..modes.interactive.theme.theme import get_theme_by_name, theme
from ..utils.paths import resolve_path
from ..utils.sleep import sleep
from .auth_guidance import (
    format_no_api_key_found_message,
    format_no_model_selected_message,
)
from .bash_executor import BashResult, execute_bash_with_operations
from .export_html import export_session_to_html
from .export_html.tool_renderer import create_tool_html_renderer
from .extensions.runner import (
    ExtensionErrorListener,
    ExtensionRunner,
    ShutdownHandler,
    emit_session_shutdown_event,
)
from .extensions.types import ToolInfo
from .extensions.wrapper import wrap_registered_tools
from .messages import BashExecutionMessage, CustomMessage
from .prompt_templates import PromptTemplate, expand_prompt_template
from .settings_manager import SettingsManager
from .source_info import SourceInfo, create_synthetic_source_info
from .system_prompt import BuildSystemPromptOptions, build_system_prompt
from .tools import ToolsOptions, create_all_tool_definitions
from .tools.bash import BashToolOptions, create_local_bash_operations
from .tools.tool_definition_wrapper import create_tool_definition_from_agent_tool

if TYPE_CHECKING:
    from agent.harness.session import BranchSummaryEntry, CompactionEntry, SessionHeader

    from .export_html import ToolHtmlRenderer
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
        RegisteredTool,
        ReplacedSessionContext,
        SessionStartEvent,
        ToolDefinition,
        ToolExecutionEndEvent,
        ToolExecutionStartEvent,
        ToolExecutionUpdateEvent,
        TreePreparation,
        TurnEndEvent,
        TurnStartEvent,
    )
    from .model_registry import ModelRegistry
    from .resource_loader import ResourceExtensionPaths, ResourceLoader
    from .slash_commands import SlashCommandInfo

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


class AgentSession:
    """agent 生命周期与会话管理的核心抽象。"""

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
        self._allowed_tool_names: set[str] | None = (
            set(opts["allowedToolNames"]) if opts.get("allowedToolNames") else None
        )
        self._excluded_tool_names: set[str] | None = (
            set(opts["excludedToolNames"]) if opts.get("excludedToolNames") else None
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

        self.agent.before_tool_call = before_tool_call
        self.agent.after_tool_call = after_tool_call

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
        self.agent.state.tools = tools

        # Rebuild base system prompt with new tool set
        self._base_system_prompt = self._rebuild_system_prompt(valid_tool_names)
        self.agent.state.system_prompt = self._base_system_prompt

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
        self, messages: AgentMessage | list[AgentMessage]
    ) -> None:
        try:
            await self.agent.prompt(messages)
            while await self._handle_post_agent_run():
                await self.agent.continue_()
        finally:
            self._flush_pending_bash_messages()

    async def _handle_post_agent_run(self) -> bool:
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

        if await self._check_compaction(msg):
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
            if last_assistant and await self._check_compaction(last_assistant, False):
                try:
                    await self.agent.continue_()
                    while await self._handle_post_agent_run():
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
                self.agent.state.system_prompt = extension_system_prompt
            else:
                # Ensure we're using the base prompt (in case previous turn had modifications)
                self.agent.state.system_prompt = self._base_system_prompt
        except Exception:
            if preflight_result:
                preflight_result(False)
            raise

        if messages is None:
            return

        if preflight_result:
            preflight_result(True)
        await self._run_agent_prompt(messages)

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
            await self._run_agent_prompt(app_message)
        else:
            self.agent.state.messages.append(app_message)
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
        self.abortRetry()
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
        self.agent.state.model = model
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
        self.agent.state.model = next_model["model"]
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
        self.agent.state.model = next_model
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

        self.agent.state.thinking_level = effective_level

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

    async def compact(self, custom_instructions: str | None = None) -> CompactionResult:
        """手动压缩会话上下文。

        先中止当前 agent 操作。
        """
        self._disconnect_from_agent()
        await self.abort()
        self._compaction_abort_controller = AbortController()
        self._emit({"type": "compaction_start", "reason": "manual"})

        try:
            if not self.model:
                raise RuntimeError(format_no_model_selected_message())

            auth = await self._get_compaction_request_auth(self.model)
            api_key = auth.get("apiKey")
            headers = auth.get("headers")
            env = auth.get("env")

            path_entries = self.sessionManager.get_branch()
            settings = self.settingsManager.get_compaction_settings()

            preparation = _unwrap_compaction(
                prepare_compaction(path_entries, cast(CompactionSettings, settings))
            )
            if not preparation or not (
                preparation["messagesToSummarize"] or preparation["turnPrefixMessages"]
            ):
                # Check why we can't compact
                last_entry = path_entries[-1] if path_entries else None
                if last_entry and last_entry.get("type") == "compaction":
                    raise RuntimeError("Already compacted")
                raise RuntimeError("Nothing to compact (session too small)")

            extension_compaction: CompactionResult | None = None
            from_extension = False

            if self._extension_runner.has_handlers("session_before_compact"):
                result = await self._extension_runner.emit(
                    {
                        "type": "session_before_compact",
                        "preparation": preparation,
                        "branchEntries": path_entries,
                        "customInstructions": custom_instructions,
                        "reason": "manual",
                        "willRetry": False,
                        "signal": self._compaction_abort_controller.signal,
                    }
                )

                if result and result.get("cancel"):
                    raise RuntimeError("Compaction cancelled")

                if result and result.get("compaction"):
                    extension_compaction = result["compaction"]
                    from_extension = True

            summary: str
            first_kept_entry_id: str
            tokens_before: int
            details: Any

            if extension_compaction:
                # Extension provided compaction content
                summary = extension_compaction.get("summary") or ""
                first_kept_entry_id = extension_compaction.get("firstKeptEntryId") or ""
                tokens_before = extension_compaction.get("tokensBefore") or 0
                details = extension_compaction.get("details")
            else:
                # Generate compaction result
                compact_result = _unwrap_compaction(
                    await compact(
                        preparation,
                        _CompactionModels(api_key, headers, env, self.agent.stream_fn),
                        self.model,
                        custom_instructions,
                        self._compaction_abort_controller.signal,
                        self.thinking_level,
                    )
                )
                summary = compact_result["summary"]
                first_kept_entry_id = compact_result["firstKeptEntryId"]
                tokens_before = compact_result["tokensBefore"]
                details = compact_result.get("details")

            if self._compaction_abort_controller.signal.aborted:
                raise RuntimeError("Compaction cancelled")

            self.sessionManager.append_compaction(
                summary, first_kept_entry_id, tokens_before, details, from_extension
            )
            new_entries = self.sessionManager.get_entries()
            session_context = self.sessionManager.build_session_context()
            self.agent.state.messages = session_context["messages"]
            estimated_tokens_after = estimate_messages_tokens(
                session_context["messages"]
            )

            # Get the saved compaction entry for the extension event
            saved_compaction_entry = cast(
                "CompactionEntry | None",
                cast(
                    Any,
                    next(
                        (
                            entry
                            for entry in new_entries
                            if entry.get("type") == "compaction"
                            and entry.get("summary") == summary
                        ),
                        None,
                    ),
                ),
            )

            if self._extension_runner and saved_compaction_entry:
                await self._extension_runner.emit(
                    {
                        "type": "session_compact",
                        "compactionEntry": saved_compaction_entry,
                        "fromExtension": from_extension,
                        "reason": "manual",
                        "willRetry": False,
                    }
                )

            compaction_result: CompactionResult = {
                "summary": summary,
                "firstKeptEntryId": first_kept_entry_id,
                "tokensBefore": tokens_before,
                "estimatedTokensAfter": estimated_tokens_after,
                "details": details,
            }
            self._emit(
                {
                    "type": "compaction_end",
                    "reason": "manual",
                    "result": compaction_result,
                    "aborted": False,
                    "willRetry": False,
                }
            )
            return compaction_result
        except Exception as error:
            message = str(error)
            aborted = (
                message == "Compaction cancelled"
                or getattr(error, "name", None) == "AbortError"
            )
            self._emit(
                {
                    "type": "compaction_end",
                    "reason": "manual",
                    "result": None,
                    "aborted": aborted,
                    "willRetry": False,
                    "errorMessage": None
                    if aborted
                    else f"Compaction failed: {message}",
                }
            )
            raise
        finally:
            self._compaction_abort_controller = None
            self._reconnect_to_agent()

    def abortCompaction(self) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """取消进行中的压缩（手动或自动）。"""
        if self._compaction_abort_controller:
            self._compaction_abort_controller.abort()
        if self._auto_compaction_abort_controller:
            self._auto_compaction_abort_controller.abort()

    def abortBranchSummary(self) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """取消进行中的分支摘要。"""
        if self._branch_summary_abort_controller:
            self._branch_summary_abort_controller.abort()

    async def _check_compaction(
        self,
        assistant_message: dict[str, Any],
        skip_aborted_check: bool = True,
    ) -> bool:
        """检查是否需要压缩并执行。

        在 agent_end 之后、提交提示词之前调用。

        两种情况：

        1. 溢出：LLM 返回上下文溢出错误，从 agent 状态移除错误消息，压缩，自动重试
        2. 阈值：上下文超过阈值，压缩，不自动重试（用户手动继续）
        """
        settings = self.settingsManager.get_compaction_settings()
        if not settings["enabled"]:
            return False

        # Skip if message was aborted (user cancelled) - unless skipAbortedCheck is false
        if skip_aborted_check and assistant_message.get("stopReason") == "aborted":
            return False

        context_window = self.model.get("contextWindow") or 0 if self.model else 0

        # Skip overflow check if the message came from a different model.
        # This handles the case where user switched from a smaller-context model (e.g. opus)
        # to a larger-context model (e.g. codex) - the overflow error from the old model
        # shouldn't trigger compaction for the new model.
        same_model = bool(
            self.model
            and assistant_message.get("provider") == self.model.get("provider")
            and assistant_message.get("model") == self.model.get("id")
        )

        # Skip compaction checks if this assistant message is older than the latest
        # compaction boundary. This prevents a stale pre-compaction usage/error
        # from retriggering compaction on the first prompt after compaction.
        compaction_entry = get_latest_compaction_entry(self.sessionManager.get_branch())
        assistant_is_from_before_compaction = (
            compaction_entry is not None
            and assistant_message.get("timestamp", 0)
            <= _iso_to_ms(compaction_entry["timestamp"])
        )
        if assistant_is_from_before_compaction:
            return False

        # Case 1: Overflow - LLM returned context overflow error, or reported usage exceeded
        # the configured window. A successful response over the configured window should compact
        # but must not retry: the assistant answer already completed and agent.continue() cannot
        # continue from an assistant message.
        if same_model and is_context_overflow(
            cast("AssistantMessage", assistant_message), context_window
        ):
            will_retry = assistant_message.get("stopReason") != "stop"

            if not will_retry:
                return await self._run_auto_compaction("overflow", False)

            if self._overflow_recovery_attempted:
                self._emit(
                    {
                        "type": "compaction_end",
                        "reason": "overflow",
                        "result": None,
                        "aborted": False,
                        "willRetry": False,
                        "errorMessage": (
                            "Context overflow recovery failed after one compact-and-retry attempt. "
                            "Try reducing context or switching to a larger-context model."
                        ),
                    }
                )
                return False

            self._overflow_recovery_attempted = True
            # Remove the error message from agent state (it IS saved to session for history,
            # but we don't want it in context for the retry)
            messages = self.agent.state.messages
            if len(messages) > 0 and messages[-1].get("role") == "assistant":
                self.agent.state.messages = messages[: len(messages) - 1]
            return await self._run_auto_compaction("overflow", will_retry)

        # Case 2: Threshold - context is getting large
        # For error messages or all-zero usage messages, estimate from the last valid response.
        # This ensures sessions that hit persistent API errors (e.g. 529) or malformed zero-usage
        # responses can still compact and do not reset context accounting.
        context_tokens: int
        usage = assistant_message.get("usage")
        direct_context_tokens = calculate_context_tokens(usage) if usage else 0
        if assistant_message.get("stopReason") == "error" or direct_context_tokens == 0:
            messages = self.agent.state.messages
            estimate = estimate_context_tokens(messages)
            if estimate.get("lastUsageIndex") is None:
                return False  # No usage data at all
            # Verify the usage source is post-compaction. Kept pre-compaction messages
            # have stale usage reflecting the old (larger) context and would falsely
            # trigger compaction right after one just finished.
            last_usage_index = estimate.get("lastUsageIndex")
            if last_usage_index is None:
                return False
            usage_msg = messages[int(last_usage_index)]
            if (
                compaction_entry
                and usage_msg.get("role") == "assistant"
                and (usage_msg.get("timestamp") or 0)
                <= _iso_to_ms(compaction_entry["timestamp"])
            ):
                return False
            context_tokens = estimate.get("tokens") or 0
        else:
            context_tokens = direct_context_tokens
        if should_compact(
            context_tokens, context_window, cast(CompactionSettings, settings)
        ):
            return await self._run_auto_compaction("threshold", False)
        return False

    async def _run_auto_compaction(
        self, reason: Literal["manual", "threshold", "overflow"], will_retry: bool
    ) -> bool:
        """内部：带事件的自动压缩。"""
        settings = self.settingsManager.get_compaction_settings()
        started = False

        try:
            if not self.model:
                return False

            api_key: str | None = None
            headers: dict[str, str] | None = None
            env: dict[str, str] | None = None
            if _uses_default_stream_fn(self.agent.stream_fn):
                auth_result = await self._model_registry.get_api_key_and_headers(
                    self.model
                )
                if not auth_result.get("ok") or not auth_result.get("apiKey"):
                    return False
                api_key = auth_result.get("apiKey")
                headers = auth_result.get("headers")
                env = auth_result.get("env")
            else:
                auth = await self._get_compaction_request_auth(self.model)
                api_key = auth.get("apiKey")
                headers = auth.get("headers")
                env = auth.get("env")

            path_entries = self.sessionManager.get_branch()

            preparation = _unwrap_compaction(
                prepare_compaction(path_entries, cast(CompactionSettings, settings))
            )
            if not preparation or not (
                preparation["messagesToSummarize"] or preparation["turnPrefixMessages"]
            ):
                return False

            self._emit({"type": "compaction_start", "reason": reason})
            self._auto_compaction_abort_controller = AbortController()
            started = True

            extension_compaction: CompactionResult | None = None
            from_extension = False

            if self._extension_runner.has_handlers("session_before_compact"):
                result = await self._extension_runner.emit(
                    {
                        "type": "session_before_compact",
                        "preparation": preparation,
                        "branchEntries": path_entries,
                        "customInstructions": None,
                        "reason": reason,
                        "willRetry": will_retry,
                        "signal": self._auto_compaction_abort_controller.signal,
                    }
                )

                if result and result.get("cancel"):
                    self._emit(
                        {
                            "type": "compaction_end",
                            "reason": reason,
                            "result": None,
                            "aborted": True,
                            "willRetry": False,
                        }
                    )
                    return False

                if result and result.get("compaction"):
                    extension_compaction = result["compaction"]
                    from_extension = True

            summary: str
            first_kept_entry_id: str
            tokens_before: int
            details: Any

            if extension_compaction:
                # Extension provided compaction content
                summary = extension_compaction.get("summary") or ""
                first_kept_entry_id = extension_compaction.get("firstKeptEntryId") or ""
                tokens_before = extension_compaction.get("tokensBefore") or 0
                details = extension_compaction.get("details")
            else:
                # Generate compaction result
                compact_result = _unwrap_compaction(
                    await compact(
                        preparation,
                        _CompactionModels(api_key, headers, env, self.agent.stream_fn),
                        self.model,
                        None,
                        self._auto_compaction_abort_controller.signal,
                        self.thinking_level,
                    )
                )
                summary = compact_result["summary"]
                first_kept_entry_id = compact_result["firstKeptEntryId"]
                tokens_before = compact_result["tokensBefore"]
                details = compact_result.get("details")

            if self._auto_compaction_abort_controller.signal.aborted:
                self._emit(
                    {
                        "type": "compaction_end",
                        "reason": reason,
                        "result": None,
                        "aborted": True,
                        "willRetry": False,
                    }
                )
                return False

            self.sessionManager.append_compaction(
                summary, first_kept_entry_id, tokens_before, details, from_extension
            )
            new_entries = self.sessionManager.get_entries()
            session_context = self.sessionManager.build_session_context()
            self.agent.state.messages = session_context["messages"]
            estimated_tokens_after = estimate_messages_tokens(
                session_context["messages"]
            )

            # Get the saved compaction entry for the extension event
            saved_compaction_entry = cast(
                "CompactionEntry | None",
                cast(
                    Any,
                    next(
                        (
                            entry
                            for entry in new_entries
                            if entry.get("type") == "compaction"
                            and entry.get("summary") == summary
                        ),
                        None,
                    ),
                ),
            )

            if self._extension_runner and saved_compaction_entry:
                await self._extension_runner.emit(
                    {
                        "type": "session_compact",
                        "compactionEntry": saved_compaction_entry,
                        "fromExtension": from_extension,
                        "reason": reason,
                        "willRetry": will_retry,
                    }
                )

            result = {
                "summary": summary,
                "firstKeptEntryId": first_kept_entry_id,
                "tokensBefore": tokens_before,
                "estimatedTokensAfter": estimated_tokens_after,
                "details": details,
            }
            self._emit(
                {
                    "type": "compaction_end",
                    "reason": reason,
                    "result": result,
                    "aborted": False,
                    "willRetry": will_retry,
                }
            )

            if will_retry:
                messages = self.agent.state.messages
                last_msg = messages[-1] if messages else None
                if (
                    last_msg
                    and last_msg.get("role") == "assistant"
                    and last_msg.get("stopReason") == "error"
                ):
                    self.agent.state.messages = messages[: len(messages) - 1]
                return True

            # Auto-compaction can complete while follow-up/steering/custom messages are waiting.
            # Continue once so queued messages are delivered.
            return self.agent.has_queued_messages()
        except Exception as error:  # noqa: BLE001 - 压缩失败编码为 compaction_end 事件
            error_message = str(error) or "compaction failed"
            if started:
                self._emit(
                    {
                        "type": "compaction_end",
                        "reason": reason,
                        "result": None,
                        "aborted": False,
                        "willRetry": False,
                        "errorMessage": (
                            f"Context overflow recovery failed: {error_message}"
                            if reason == "overflow"
                            else f"Auto-compaction failed: {error_message}"
                        ),
                    }
                )
            return False
        finally:
            self._auto_compaction_abort_controller = None

    def setAutoCompactionEnabled(self, enabled: bool) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """切换自动压缩设置。"""
        self.settingsManager.set_compaction_enabled(enabled)

    @property
    def autoCompactionEnabled(self) -> bool:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """是否启用自动压缩。"""
        return self.settingsManager.get_compaction_enabled()

    # =========================================================================
    # Extension bindings
    # =========================================================================

    async def bindExtensions(self, bindings: ExtensionBindings) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """绑定扩展 UI、模式、命令上下文与生命周期回调。"""
        if bindings.get("uiContext") is not None:
            self._extension_ui_context = bindings["uiContext"]
        if bindings.get("mode") is not None:
            self._extension_mode = bindings["mode"]
        if bindings.get("commandContextActions") is not None:
            self._extension_command_context_actions = bindings["commandContextActions"]
        if bindings.get("abortHandler") is not None:
            self._extension_abort_handler = bindings["abortHandler"]
        if bindings.get("shutdownHandler") is not None:
            self._extension_shutdown_handler = bindings["shutdownHandler"]
        if bindings.get("onError") is not None:
            self._extension_error_listener = bindings["onError"]

        self._apply_extension_bindings(self._extension_runner)
        await self._extension_runner.emit(self._session_start_event)
        await self.extendResourcesFromExtensions(
            "reload"
            if self._session_start_event.get("reason") == "reload"
            else "startup"
        )

    async def extendResourcesFromExtensions(self, reason: str) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """把扩展发现的技能、提示词和主题路径加入资源加载器。"""
        if not self._extension_runner.has_handlers("resources_discover"):
            return

        result = await self._extension_runner.emit_resources_discover(self._cwd, reason)
        skill_paths = result["skillPaths"]
        prompt_paths = result["promptPaths"]
        theme_paths = result["themePaths"]

        if len(skill_paths) == 0 and len(prompt_paths) == 0 and len(theme_paths) == 0:
            return

        extension_paths: ResourceExtensionPaths = {
            "skillPaths": self.buildExtensionResourcePaths(skill_paths),
            "promptPaths": self.buildExtensionResourcePaths(prompt_paths),
            "themePaths": self.buildExtensionResourcePaths(theme_paths),
        }

        self._resource_loader.extend_resources(extension_paths)
        self._base_system_prompt = self._rebuild_system_prompt(
            self.getActiveToolNames()
        )
        self.agent.state.system_prompt = self._base_system_prompt

    def buildExtensionResourcePaths(  # noqa: N802 - AgentSession 公共 API/待全仓同步
        self, entries: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """构造扩展资源路径及其来源元数据。"""
        result: list[dict[str, Any]] = []
        for entry in entries:
            source = self.getExtensionSourceLabel(entry["extensionPath"])
            base_dir = (
                None
                if entry["extensionPath"].startswith("<")
                else os.path.dirname(entry["extensionPath"])
            )
            result.append(
                {
                    "path": entry["path"],
                    "metadata": {
                        "source": source,
                        "scope": "temporary",
                        "origin": "top-level",
                        "baseDir": base_dir,
                    },
                }
            )
        return result

    def getExtensionSourceLabel(self, extensionPath: str) -> str:  # noqa: N802, N803 - AgentSession 公共 API/待全仓同步
        """返回扩展路径的展示标签。"""
        if extensionPath.startswith("<"):
            return "extension:" + re.sub(r"[<>]", "", extensionPath)
        base = os.path.basename(extensionPath)
        name = re.sub(r"\.py$", "", base)
        return f"extension:{name}"

    def _apply_extension_bindings(self, runner: ExtensionRunner) -> None:
        runner.set_ui_context(self._extension_ui_context, self._extension_mode)
        runner.bind_command_context(self._extension_command_context_actions)

        if self._extension_error_unsubscriber:
            self._extension_error_unsubscriber()
        self._extension_error_unsubscriber = (
            runner.on_error(self._extension_error_listener)
            if self._extension_error_listener
            else None
        )

    def _refresh_current_model_from_registry(self) -> None:
        current_model = self.model
        if not current_model:
            return

        refreshed_model = self._model_registry.find(
            current_model["provider"], current_model["id"]
        )
        if not refreshed_model or refreshed_model is current_model:
            return

        self.agent.state.model = cast("Model", refreshed_model)

    def _bind_extension_core(self, runner: ExtensionRunner) -> None:
        def get_commands() -> list[SlashCommandInfo]:
            extension_commands = cast(
                "list[SlashCommandInfo]",
                cast(
                    Any,
                    [
                        {
                            "name": command.get("invocationName") or "",
                            "description": command.get("description"),
                            "source": "extension",
                            "sourceInfo": command.get("sourceInfo"),
                        }
                        for command in runner.get_registered_commands()
                    ],
                ),
            )

            templates: list[SlashCommandInfo] = [
                {
                    "name": template.get("name"),
                    "description": template.get("description"),
                    "source": "prompt",
                    "sourceInfo": template.get("sourceInfo"),
                }
                for template in self.promptTemplates
            ]

            skills: list[SlashCommandInfo] = [
                {
                    "name": f"skill:{skill.get('name')}",
                    "description": skill.get("description"),
                    "source": "skill",
                    "sourceInfo": skill.get("sourceInfo"),
                }
                for skill in self._resource_loader.get_skills()["skills"]
            ]

            return [*extension_commands, *templates, *skills]

        def send_message(message: Any, options: Any = None) -> None:
            async def _send() -> None:
                try:
                    await self.sendCustomMessage(message, options)
                except Exception as err:  # noqa: BLE001 - 异步发送失败经 extension runner 上报
                    runner.emit_error(
                        {
                            "extensionPath": "<runtime>",
                            "event": "send_message",
                            "error": str(err),
                        }
                    )

            _fire_and_forget(_send())

        def send_user_message(content: Any, options: Any = None) -> None:
            async def _send() -> None:
                try:
                    await self.sendUserMessage(content, options)
                except Exception as err:  # noqa: BLE001 - 异步发送失败经 extension runner 上报
                    runner.emit_error(
                        {
                            "extensionPath": "<runtime>",
                            "event": "send_user_message",
                            "error": str(err),
                        }
                    )

            _fire_and_forget(_send())

        async def set_model(model: Model) -> bool:
            if not self.modelRegistry.has_configured_auth(model):
                return False
            await self.setModel(model)
            return True

        def abort_handler() -> None:
            if self._extension_abort_handler:
                self._extension_abort_handler()
                return
            _fire_and_forget(self.abort())

        def shutdown_handler() -> None:
            if self._extension_shutdown_handler:
                result = self._extension_shutdown_handler()
                if inspect.isawaitable(result):
                    _fire_and_forget(result)

        def compact_handler(options: Any) -> None:
            async def _compact() -> None:
                try:
                    result = await self.compact(
                        (options or {}).get("customInstructions")
                    )
                    on_complete = (options or {}).get("onComplete")
                    if on_complete:
                        on_complete(result)
                except Exception as error:  # noqa: BLE001 - 失败交给调用方提供的 on_error
                    on_error = (options or {}).get("onError")  # noqa: N806 - AgentSession 公共 API/待全仓同步
                    if on_error:
                        on_error(
                            error
                            if isinstance(error, Exception)
                            else RuntimeError(str(error))
                        )

            _fire_and_forget(_compact())

        def append_entry(customType: str, data: Any = None) -> None:  # noqa: N803 - 扩展 API/协议名
            self.sessionManager.append_custom_entry(customType, data)

        def set_label(entryId: str, label: str | None) -> None:  # noqa: N803 - 扩展 API/协议名
            self.sessionManager.append_label_change(entryId, label)

        def register_provider(name: str, config: Any) -> None:
            self._model_registry.register_provider(name, config)
            self._refresh_current_model_from_registry()

        def unregister_provider(name: str) -> None:
            self._model_registry.unregister_provider(name)
            self._refresh_current_model_from_registry()

        runner.bind_core(
            {
                "sendMessage": send_message,
                "sendUserMessage": send_user_message,
                "appendEntry": append_entry,
                "setSessionName": lambda name: self.setSessionName(name),
                "getSessionName": lambda: self.sessionManager.get_session_name(),
                "setLabel": set_label,
                "getActiveTools": lambda: self.getActiveToolNames(),
                "getAllTools": lambda: self.getAllTools(),
                "setActiveTools": lambda toolNames: self.setActiveToolsByName(  # noqa: N803 - AgentSession 公共 API/待全仓同步
                    toolNames
                ),
                "refreshTools": lambda: self._refresh_tool_registry(),
                "getCommands": get_commands,
                "setModel": set_model,
                "getThinkingLevel": lambda: self.thinking_level,
                "setThinkingLevel": lambda level: self.setThinkingLevel(level),
            },
            {
                "getModel": lambda: self.model,
                "isIdle": lambda: not self.isStreaming,
                "isProjectTrusted": lambda: self.settingsManager.is_project_trusted(),
                "getSignal": lambda: self.agent.signal,
                "abort": abort_handler,
                "hasPendingMessages": lambda: self.pendingMessageCount > 0,
                "shutdown": shutdown_handler,
                "getContextUsage": lambda: self.getContextUsage(),
                "compact": compact_handler,
                "getSystemPrompt": lambda: self.system_prompt,
                "getSystemPromptOptions": lambda: self._base_system_prompt_options,
            },
            {
                "registerProvider": register_provider,
                "unregisterProvider": unregister_provider,
            },
        )

    def _refresh_tool_registry(self, options: dict[str, Any] | None = None) -> None:
        options = options or {}
        previous_registry_names = set(self._tool_registry.keys())
        previous_active_tool_names = self.getActiveToolNames()
        allowed_tool_names = self._allowed_tool_names
        excluded_tool_names = self._excluded_tool_names

        def is_allowed_tool(name: str) -> bool:
            return (not allowed_tool_names or name in allowed_tool_names) and (
                excluded_tool_names is None or name not in excluded_tool_names
            )

        registered_tools = self._extension_runner.get_all_registered_tools()
        sdk_tools: list[RegisteredTool] = [
            {
                "definition": definition,
                "sourceInfo": create_synthetic_source_info(
                    f"<sdk:{definition['name']}>", {"source": "sdk"}
                ),
            }
            for definition in self._custom_tools
        ]
        all_custom_tools = [*registered_tools, *sdk_tools]
        all_custom_tools = [
            tool
            for tool in all_custom_tools
            if is_allowed_tool(tool["definition"]["name"])
        ]

        definition_registry: dict[str, ToolDefinitionEntry] = {
            name: {
                "definition": definition,
                "sourceInfo": create_synthetic_source_info(
                    f"<builtin:{name}>", {"source": "builtin"}
                ),
            }
            for name, definition in self._base_tool_definitions.items()
            if is_allowed_tool(name)
        }
        for tool in all_custom_tools:
            definition_registry[tool["definition"]["name"]] = {
                "definition": tool["definition"],
                "sourceInfo": tool["sourceInfo"],
            }

        self._tool_definitions = definition_registry
        self._tool_prompt_snippets = {}
        for entry in definition_registry.values():
            definition = entry["definition"]
            snippet = self._normalize_prompt_snippet(definition.get("promptSnippet"))
            if snippet:
                self._tool_prompt_snippets[definition["name"]] = snippet

        self._tool_prompt_guidelines = {}
        for entry in definition_registry.values():
            definition = entry["definition"]
            guidelines = self._normalize_prompt_guidelines(
                definition.get("promptGuidelines")
            )
            if len(guidelines) > 0:
                self._tool_prompt_guidelines[definition["name"]] = guidelines

        runner = self._extension_runner
        wrapped_extension_tools = wrap_registered_tools(all_custom_tools, runner)
        builtin_registered: list[RegisteredTool] = [
            {
                "definition": definition,
                "sourceInfo": create_synthetic_source_info(
                    f"<builtin:{definition['name']}>", {"source": "builtin"}
                ),
            }
            for definition in self._base_tool_definitions.values()
            if is_allowed_tool(definition["name"])
        ]
        wrapped_built_in_tools = wrap_registered_tools(builtin_registered, runner)

        tool_registry: dict[str, AgentTool] = {
            tool.name: tool for tool in wrapped_built_in_tools
        }
        for tool in wrapped_extension_tools:
            tool_registry[tool.name] = tool
        self._tool_registry = tool_registry

        next_active_tool_names = list(
            options["activeToolNames"]
            if options.get("activeToolNames") is not None
            else previous_active_tool_names
        )
        next_active_tool_names = [
            name for name in next_active_tool_names if is_allowed_tool(name)
        ]

        if allowed_tool_names:
            for tool_name in self._tool_registry:
                if tool_name in allowed_tool_names:
                    next_active_tool_names.append(tool_name)
        elif options.get("includeAllExtensionTools"):
            for tool in wrapped_extension_tools:
                next_active_tool_names.append(tool.name)
        elif options.get("activeToolNames") is None:
            for tool_name in self._tool_registry:
                if tool_name not in previous_registry_names:
                    next_active_tool_names.append(tool_name)

        self.setActiveToolsByName(list(dict.fromkeys(next_active_tool_names)))

    def _build_runtime(self, options: dict[str, Any]) -> None:
        auto_resize_images = self.settingsManager.get_image_auto_resize()
        shell_command_prefix = self.settingsManager.get_shell_command_prefix()
        shell_path = self.settingsManager.get_shell_path()
        base_tool_definitions: dict[str, Any]
        if self._base_tools_override:
            base_tool_definitions = {
                name: create_tool_definition_from_agent_tool(tool)
                for name, tool in self._base_tools_override.items()
            }
        else:
            bash_options: BashToolOptions = {}
            if shell_command_prefix is not None:
                bash_options["command_prefix"] = shell_command_prefix
            if shell_path is not None:
                bash_options["shell_path"] = shell_path
            tools_options: ToolsOptions = {
                "read": {"autoResizeImages": auto_resize_images},
                "bash": bash_options,
            }
            # create_all_tool_definitions 返回更精确的 ToolName 键类型；
            # 这里只把它当作通用工具表使用。
            base_tool_definitions = cast(
                "dict[str, Any]", create_all_tool_definitions(self._cwd, tools_options)
            )

        self._base_tool_definitions = dict(base_tool_definitions)

        extensions_result = self._resource_loader.get_extensions()
        flag_values = options.get("flagValues")
        if flag_values:
            runtime_flag_values = extensions_result["runtime"].flagValues
            for name, value in flag_values.items():
                runtime_flag_values[name] = value

        self._extension_runner = ExtensionRunner(
            extensions_result["extensions"],
            extensions_result["runtime"],
            self._cwd,
            self.sessionManager,
            self._model_registry,
        )
        if self._extension_runner_ref is not None:
            self._extension_runner_ref["current"] = self._extension_runner
        self._bind_extension_core(self._extension_runner)
        self._apply_extension_bindings(self._extension_runner)

        default_active_tool_names = (
            list(self._base_tools_override.keys())
            if self._base_tools_override
            else ["read", "bash", "edit", "write"]
        )
        base_active_tool_names = (
            options["activeToolNames"]
            if options.get("activeToolNames") is not None
            else default_active_tool_names
        )
        self._refresh_tool_registry(
            {
                "activeToolNames": base_active_tool_names,
                "includeAllExtensionTools": options.get("includeAllExtensionTools"),
            }
        )

    async def reload(self, options: dict[str, Any] | None = None) -> None:
        """重新加载设置、资源与扩展运行时。"""
        options = options or {}
        previous_flag_values = self._extension_runner.get_flag_values()
        await emit_session_shutdown_event(
            self._extension_runner, {"type": "session_shutdown", "reason": "reload"}
        )
        await self.settingsManager.reload()
        self.syncQueueModesFromSettings()
        await self._resource_loader.reload()
        self._build_runtime(
            {
                "activeToolNames": self.getActiveToolNames(),
                "flagValues": previous_flag_values,
                "includeAllExtensionTools": True,
            }
        )

        has_bindings = (
            self._extension_ui_context
            or self._extension_command_context_actions
            or self._extension_shutdown_handler
            or self._extension_error_listener
        )
        if has_bindings:
            before_session_start = options.get("beforeSessionStart")
            if before_session_start:
                await maybe_await(before_session_start())
            await self._extension_runner.emit(
                {
                    "type": "session_start",
                    "reason": "reload",
                    "previousSessionFile": None,
                }
            )
            await self.extendResourcesFromExtensions("reload")

    # =========================================================================
    # Auto-Retry
    # =========================================================================

    def _is_non_retryable_provider_limit_error(self, error_message: str) -> bool:
        return bool(
            re.search(
                r"GoUsageLimitError|FreeUsageLimitError|Monthly usage limit reached|available balance|"
                r"insufficient_quota|out of budget|quota exceeded|billing",
                error_message,
                re.IGNORECASE,
            )
        )

    def _is_retryable_error(self, message: dict[str, Any]) -> bool:
        """检查错误是否可重试（过载、限流、服务器错误）。

        上下文溢出错误不可重试（由压缩处理）。
        """
        if message.get("stopReason") != "error" or not message.get("errorMessage"):
            return False

        # Context overflow is handled by compaction, not retry
        context_window = self.model.get("contextWindow") or 0 if self.model else 0
        if is_context_overflow(cast("AssistantMessage", message), context_window):
            return False

        err = message["errorMessage"]
        if self._is_non_retryable_provider_limit_error(err):
            return False
        # Match: overloaded_error, provider returned error, rate limit, 429, 500, 502, 503, 504,
        # service unavailable, network/connection errors (including connection lost), WebSocket
        # transport closes/errors, fetch failed, premature stream endings, HTTP/2 closed before
        # response, terminated, retry delay exceeded
        return bool(
            re.search(
                r"overloaded|provider.?returned.?error|rate.?limit|too many requests|429|500|502|503|504|"
                r"service.?unavailable|server.?error|internal.?error|network.?error|connection.?error|"
                r"connection.?refused|connection.?lost|websocket.?closed|websocket.?error|"
                r"other side closed|fetch failed|upstream.?connect|reset before headers|socket hang up|"
                r"ended without|stream ended before message_stop|http2 request did not get a response|"
                r"timed? out|timeout|terminated|retry delay",
                err,
                re.IGNORECASE,
            )
        )

    async def _prepare_retry(self, message: dict[str, Any]) -> bool:
        """为指数退避的继续重试准备可重试错误。

        调用方应继续 agent 时返回 true，否则 false。
        """
        settings = self.settingsManager.get_retry_settings()
        if not settings["enabled"]:
            return False

        self._retry_attempt += 1

        if self._retry_attempt > settings["maxRetries"]:
            # Preserve the completed attempt count so post-run handling can emit the final failure.
            self._retry_attempt -= 1
            return False

        delay_ms = settings["baseDelayMs"] * 2 ** (self._retry_attempt - 1)

        self._emit(
            {
                "type": "auto_retry_start",
                "attempt": self._retry_attempt,
                "maxAttempts": settings["maxRetries"],
                "delayMs": delay_ms,
                "errorMessage": message.get("errorMessage") or "Unknown error",
            }
        )

        # Remove error message from agent state (keep in session for history)
        messages = self.agent.state.messages
        if len(messages) > 0 and messages[-1].get("role") == "assistant":
            self.agent.state.messages = messages[: len(messages) - 1]

        # Wait with exponential backoff (abortable)
        self._retry_abort_controller = AbortController()
        try:
            await sleep(delay_ms, self._retry_abort_controller.signal)
        except Exception:  # noqa: BLE001 - Aborted during sleep; emit end event so UI can clean up
            attempt = self._retry_attempt
            self._retry_attempt = 0
            self._emit(
                {
                    "type": "auto_retry_end",
                    "success": False,
                    "attempt": attempt,
                    "finalError": "Retry cancelled",
                }
            )
            return False
        finally:
            self._retry_abort_controller = None

        return True

    def abortRetry(self) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """取消进行中的重试。"""
        if self._retry_abort_controller:
            self._retry_abort_controller.abort()

    @property
    def isRetrying(self) -> bool:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """自动重试是否正在进行。"""
        return self._retry_abort_controller is not None

    @property
    def autoRetryEnabled(self) -> bool:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """是否启用自动重试。"""
        return self.settingsManager.get_retry_enabled()

    def setAutoRetryEnabled(self, enabled: bool) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """切换自动重试设置。"""
        self.settingsManager.set_retry_enabled(enabled)

    # =========================================================================
    # Bash Execution
    # =========================================================================

    async def executeBash(  # noqa: N802 - AgentSession 公共 API/待全仓同步
        self,
        command: str,
        onChunk: Callable[[str], Any] | None = None,  # noqa: N803 - AgentSession 公共 API/待全仓同步
        options: dict[str, Any] | None = None,
    ) -> BashResult:
        """执行 bash 命令。

        将结果加入 agent 上下文与会话。

        ``options.excludeFromContext``：为真时命令输出不发送给 LLM（!! 前缀）。
        ``options.operations``：用于远程执行的自定义 BashOperations。
        """
        options = options or {}
        self._bash_abort_controller = AbortController()

        # Apply command prefix if configured (e.g., "shopt -s expand_aliases" for alias support)
        prefix = self.settingsManager.get_shell_command_prefix()
        shell_path = self.settingsManager.get_shell_path()
        resolved_command = f"{prefix}\n{command}" if prefix else command

        try:
            result = await execute_bash_with_operations(
                resolved_command,
                self.sessionManager.get_cwd(),
                options.get("operations")
                or create_local_bash_operations({"shell_path": shell_path}),
                {
                    "onChunk": onChunk,
                    "signal": self._bash_abort_controller.signal,
                },
            )

            self.recordBashResult(command, result, options)
            return result
        finally:
            self._bash_abort_controller = None

    def recordBashResult(  # noqa: N802 - AgentSession 公共 API/待全仓同步
        self,
        command: str,
        result: BashResult,
        options: dict[str, Any] | None = None,
    ) -> None:
        """在会话历史中记录 bash 执行结果。

        供 executeBash 以及自行处理 bash 执行的扩展使用。
        """
        options = options or {}
        bash_message: BashExecutionMessage = {
            "role": "bashExecution",
            "command": command,
            "output": result["output"],
            "exitCode": result["exitCode"],
            "cancelled": result["cancelled"],
            "truncated": result["truncated"],
            "timestamp": now_ms(),
        }
        if (full_output_path := result.get("fullOutputPath")) is not None:
            bash_message["fullOutputPath"] = full_output_path
        if (exclude_from_context := options.get("excludeFromContext")) is not None:
            bash_message["excludeFromContext"] = cast("bool", exclude_from_context)

        # If agent is streaming, defer adding to avoid breaking tool_use/tool_result ordering
        if self.isStreaming:
            # Queue for later - will be flushed on agent_end
            self._pending_bash_messages.append(bash_message)
        else:
            # Add to agent state immediately
            self.agent.state.messages.append(cast(Any, bash_message))

            # Save to session
            self.sessionManager.append_message(bash_message)

    def abortBash(self) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """取消正在运行的 bash 命令。"""
        if self._bash_abort_controller:
            self._bash_abort_controller.abort()

    @property
    def isBashRunning(self) -> bool:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """bash 命令是否正在运行。"""
        return self._bash_abort_controller is not None

    @property
    def hasPendingBashMessages(self) -> bool:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """是否有待 flush 的 bash 消息。"""
        return len(self._pending_bash_messages) > 0

    def _flush_pending_bash_messages(self) -> None:
        """将待处理 bash 消息 flush 到 agent 状态与会话。

        agent turn 完成后调用，以维持正确的消息顺序。
        """
        if len(self._pending_bash_messages) == 0:
            return

        for bash_message in self._pending_bash_messages:
            # Add to agent state
            self.agent.state.messages.append(cast(Any, bash_message))

            # Save to session
            self.sessionManager.append_message(bash_message)

        self._pending_bash_messages = []

    # =========================================================================
    # Session Management
    # =========================================================================

    def setSessionName(self, name: str) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """为当前会话设置显示名称。"""
        self.sessionManager.append_session_info(name)
        self._emit(
            {
                "type": "session_info_changed",
                "name": self.sessionManager.get_session_name(),
            }
        )

    # =========================================================================
    # Tree Navigation
    # =========================================================================

    async def navigateTree(  # noqa: N802 - AgentSession 公共 API/待全仓同步
        self,
        targetId: str,  # noqa: N803 - AgentSession 公共 API/待全仓同步
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """导航到会话树中的不同节点。

        与创建新会话文件的 fork() 不同，此操作留在同一文件中。

        ``options.summarize``：用户是否希望摘要被放弃的分支。
        ``options.customInstructions``：摘要器的自定义指令。
        ``options.replaceInstructions``：为真时 customInstructions 替换默认提示词。
        ``options.label``：附加到分支摘要条目的标签。

        返回包含 editorText（若为用户消息）与 cancelled 状态的结果。
        """
        options = options or {}
        old_leaf_id = self.sessionManager.get_leaf_id()

        # No-op if already at target
        if targetId == old_leaf_id:
            return {"cancelled": False}

        # Model required for summarization
        if options.get("summarize") and not self.model:
            raise RuntimeError("No model available for summarization")

        target_entry = self.sessionManager.get_entry(targetId)
        if not target_entry:
            raise RuntimeError(f"Entry {targetId} not found")

        # Collect entries to summarize (from old leaf to common ancestor)
        collected = await collect_entries_for_branch_summary(
            self.sessionManager, old_leaf_id, targetId
        )
        entries_to_summarize = collected.get("entries") or []
        common_ancestor_id = collected.get("commonAncestorId")

        # Prepare event data - mutable so extensions can override
        custom_instructions = options.get("customInstructions")
        replace_instructions = options.get("replaceInstructions")
        label = options.get("label")

        preparation: TreePreparation = {
            "targetId": targetId,
            "oldLeafId": old_leaf_id,
            "commonAncestorId": common_ancestor_id,
            "entriesToSummarize": entries_to_summarize,
            "userWantsSummary": bool(options.get("summarize")),
            "customInstructions": custom_instructions,
            "replaceInstructions": replace_instructions,
            "label": label,
        }

        # Set up abort controller for summarization
        self._branch_summary_abort_controller = AbortController()

        try:
            extension_summary: dict[str, Any] | None = None
            from_extension = False

            # Emit session_before_tree event
            if self._extension_runner.has_handlers("session_before_tree"):
                result = await self._extension_runner.emit(
                    {
                        "type": "session_before_tree",
                        "preparation": preparation,
                        "signal": self._branch_summary_abort_controller.signal,
                    }
                )

                if result and result.get("cancel"):
                    return {"cancelled": True}

                if result and result.get("summary") and options.get("summarize"):
                    extension_summary = result["summary"]
                    from_extension = True

                # Allow extensions to override instructions and label
                if result and result.get("customInstructions") is not None:
                    custom_instructions = result["customInstructions"]
                if result and result.get("replaceInstructions") is not None:
                    replace_instructions = result["replaceInstructions"]
                if result and result.get("label") is not None:
                    label = result["label"]

            # Run default summarizer if needed
            summary_text: str | None = None
            summary_details: Any = None
            if (
                options.get("summarize")
                and len(entries_to_summarize) > 0
                and not extension_summary
            ):
                model = self.model
                if model is None:
                    raise RuntimeError(format_no_model_selected_message())
                auth = await self._get_required_request_auth(model)
                branch_summary_settings = (
                    self.settingsManager.get_branch_summary_settings()
                )
                result = await generate_branch_summary(
                    entries_to_summarize,
                    {
                        "models": _CompactionModels(
                            auth.get("apiKey"),
                            auth.get("headers"),
                            auth.get("env"),
                            self.agent.stream_fn,
                        ),
                        "model": model,
                        "signal": self._branch_summary_abort_controller.signal,
                        "customInstructions": custom_instructions,
                        "replaceInstructions": replace_instructions,
                        "reserveTokens": branch_summary_settings["reserveTokens"],
                    },
                )
                if not result["ok"]:
                    error = result["error"]
                    if getattr(error, "code", None) == "aborted":
                        return {"cancelled": True, "aborted": True}
                    raise RuntimeError(str(error))
                branch_summary = result.get("value") or {}
                summary_text = branch_summary.get("summary")
                summary_details = {
                    "readFiles": branch_summary.get("readFiles") or [],
                    "modifiedFiles": branch_summary.get("modifiedFiles") or [],
                }
            elif extension_summary:
                summary_text = extension_summary.get("summary")
                summary_details = extension_summary.get("details")

            # Determine the new leaf position based on target type
            new_leaf_id: str | None
            editor_text: str | None = None

            if (
                target_entry.get("type") == "message"
                and target_entry["message"].get("role") == "user"
            ):
                # User message: leaf = parent (null if root), text goes to editor
                new_leaf_id = target_entry.get("parentId")
                editor_text = self._extract_user_message_text(
                    target_entry["message"].get("content")
                )
            elif target_entry.get("type") == "custom_message":
                # Custom message: leaf = parent (null if root), text goes to editor
                new_leaf_id = target_entry.get("parentId")
                content = target_entry.get("content")
                editor_text = (
                    content
                    if isinstance(content, str)
                    else "".join(
                        block.get("text") or ""
                        for block in (content or [])
                        if block.get("type") == "text"
                    )
                )
            else:
                # Non-user message: leaf = selected node
                new_leaf_id = targetId

            # Switch leaf (with or without summary)
            # Summary is attached at the navigation target position (newLeafId), not the old branch
            summary_entry: BranchSummaryEntry | None = None
            if summary_text:
                # Create summary at target position (can be null for root)
                summary_id = self.sessionManager.branch_with_summary(
                    new_leaf_id,
                    summary_text,
                    summary_details,
                    from_extension,
                )
                summary_entry = cast(
                    "BranchSummaryEntry | None",
                    self.sessionManager.get_entry(summary_id),
                )

                # Attach label to the summary entry
                if label:
                    self.sessionManager.append_label_change(summary_id, label)
            elif new_leaf_id is None:
                # No summary, navigating to root - reset leaf
                self.sessionManager.reset_leaf()
            else:
                # No summary, navigating to non-root
                self.sessionManager.branch(new_leaf_id)

            # Attach label to target entry when not summarizing (no summary entry to label)
            if label and not summary_text:
                self.sessionManager.append_label_change(targetId, label)

            # Update agent state
            session_context = self.sessionManager.build_session_context()
            self.agent.state.messages = session_context["messages"]

            # Emit session_tree event
            await self._extension_runner.emit(
                {
                    "type": "session_tree",
                    "newLeafId": self.sessionManager.get_leaf_id(),
                    "oldLeafId": old_leaf_id,
                    "summaryEntry": summary_entry,
                    "fromExtension": from_extension if summary_text else None,
                }
            )

            # Emit to custom tools

            return {
                "editorText": editor_text,
                "cancelled": False,
                "summaryEntry": summary_entry,
            }
        finally:
            self._branch_summary_abort_controller = None

    def getUserMessagesForForking(self) -> list[dict[str, str]]:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """获取会话中所有用户消息，供 fork 选择器使用。"""
        entries = self.sessionManager.get_entries()
        result: list[dict[str, str]] = []

        for entry in entries:
            if entry.get("type") != "message":
                continue
            if entry["message"].get("role") != "user":
                continue

            text = self._extract_user_message_text(entry["message"].get("content"))
            if text:
                result.append({"entryId": entry["id"], "text": text})

        return result

    def _extract_user_message_text(self, content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "".join(
                block.get("text") or ""
                for block in content
                if block.get("type") == "text"
            )
        return ""

    def getSessionStats(self) -> SessionStats:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """获取会话统计。"""
        state = self.state
        user_messages = len([m for m in state.messages if m.get("role") == "user"])
        assistant_messages = len(
            [m for m in state.messages if m.get("role") == "assistant"]
        )
        tool_results = len([m for m in state.messages if m.get("role") == "toolResult"])

        tool_calls = 0
        total_input = 0
        total_output = 0
        total_cache_read = 0
        total_cache_write = 0
        total_cost = 0

        for message in state.messages:
            if message.get("role") == "assistant":
                assistant_msg = cast("AssistantMessage", message)
                tool_calls += len(
                    [
                        c
                        for c in (assistant_msg.get("content") or [])
                        if c.get("type") == "toolCall"
                    ]
                )
                usage = assistant_msg.get("usage") or {}
                total_input += usage.get("input") or 0
                total_output += usage.get("output") or 0
                total_cache_read += usage.get("cacheRead") or 0
                total_cache_write += usage.get("cacheWrite") or 0
                total_cost += (usage.get("cost") or {}).get("total") or 0

        return {
            "sessionFile": self.sessionFile,
            "sessionId": self.session_id,
            "userMessages": user_messages,
            "assistantMessages": assistant_messages,
            "toolCalls": tool_calls,
            "toolResults": tool_results,
            "totalMessages": len(state.messages),
            "tokens": {
                "input": total_input,
                "output": total_output,
                "cacheRead": total_cache_read,
                "cacheWrite": total_cache_write,
                "total": total_input
                + total_output
                + total_cache_read
                + total_cache_write,
            },
            "cost": total_cost,
            "contextUsage": self.getContextUsage(),
        }

    def getContextUsage(self) -> ContextUsage | None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """返回当前上下文用量估算；无法可靠估算时 tokens 为 None。"""
        model = self.model
        if not model:
            return None

        context_window = model.get("contextWindow") or 0
        if context_window <= 0:
            return None

        # After compaction, the last assistant usage reflects pre-compaction context size.
        # We can only trust usage from an assistant that responded after the latest compaction.
        # If no such assistant exists, context token count is unknown until the next LLM response.
        branch_entries = self.sessionManager.get_branch()
        latest_compaction = get_latest_compaction_entry(branch_entries)

        if latest_compaction:
            # Check if there's a valid assistant usage after the compaction boundary
            compaction_index = -1
            for index, entry in enumerate(branch_entries):
                if entry is latest_compaction:
                    compaction_index = index
            has_post_compaction_usage = False
            for index in range(len(branch_entries) - 1, compaction_index, -1):
                entry = branch_entries[index]
                if (
                    entry.get("type") == "message"
                    and entry["message"].get("role") == "assistant"
                ):
                    assistant = entry["message"]
                    if assistant.get("stopReason") not in ("aborted", "error"):
                        context_tokens = calculate_context_tokens(
                            assistant.get("usage")
                        )
                        if context_tokens > 0:
                            has_post_compaction_usage = True
                            break

            if not has_post_compaction_usage:
                return {
                    "tokens": None,
                    "contextWindow": context_window,
                    "percent": None,
                }

        estimate = estimate_context_tokens(self.messages)
        percent = (estimate["tokens"] / context_window) * 100

        return {
            "tokens": estimate["tokens"],
            "contextWindow": context_window,
            "percent": percent,
        }

    async def exportToHtml(self, outputPath: str | None = None) -> str:  # noqa: N802, N803 - AgentSession 公共 API/待全仓同步
        """将会话导出为 HTML。

        ``outputPath``：可选输出路径（默认会话目录）。

        返回导出文件的路径。
        """
        configured_theme_name = self.settingsManager.get_theme()
        theme_name = (
            configured_theme_name
            if configured_theme_name and get_theme_by_name(configured_theme_name)
            else None
        )

        # Create tool renderer if we have an extension runner (for custom tool HTML rendering)
        tool_renderer: ToolHtmlRenderer = create_tool_html_renderer(
            {
                "getToolDefinition": lambda name: self.getToolDefinition(name),
                "theme": theme,
                "cwd": self.sessionManager.get_cwd(),
            }
        )

        return await export_session_to_html(
            self.sessionManager,
            self.state,
            {
                "outputPath": outputPath,
                "themeName": theme_name,
                "toolRenderer": tool_renderer,
            },
        )

    def exportToJsonl(self, outputPath: str | None = None) -> str:  # noqa: N802, N803 - AgentSession 公共 API/待全仓同步
        """将当前会话分支导出为 JSONL 文件。

        写入会话头，随后是当前分支路径上的所有条目。

        ``outputPath``：目标文件路径；省略时在 cwd 生成带时间戳的文件。

        返回解析后的输出文件路径。
        """
        file_path = resolve_path(
            outputPath
            if outputPath is not None
            else f"session-{re.sub(r'[:.]', '-', iso_now())}.jsonl",
            os.getcwd(),
        )
        directory = os.path.dirname(file_path)
        if directory and not os.path.exists(directory):
            os.makedirs(directory, exist_ok=True)

        header: SessionHeader = {
            "type": "session",
            "version": CURRENT_SESSION_VERSION,
            "id": self.sessionManager.get_session_id(),
            "timestamp": iso_now(),
            "cwd": self.sessionManager.get_cwd(),
        }

        branch_entries = self.sessionManager.get_branch()
        lines = [json.dumps(header, separators=(",", ":"))]

        # Re-chain parentIds to form a linear sequence
        prev_id: str | None = None
        for entry in branch_entries:
            linear = dict(entry)
            linear["parentId"] = prev_id
            lines.append(json.dumps(linear, separators=(",", ":")))
            prev_id = entry["id"]

        Path(file_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
        return file_path

    # =========================================================================
    # Utilities
    # =========================================================================

    def getLastAssistantText(self) -> str | None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """获取最后一条 assistant 消息的文本内容。

        供 /copy 命令使用。

        返回文本内容；若无 assistant 消息则返回 None。
        """
        last_assistant = None
        for message in reversed(self.messages):
            if message.get("role") != "assistant":
                continue
            msg = message
            # Skip aborted messages with no content
            if (
                msg.get("stopReason") == "aborted"
                and len(msg.get("content") or []) == 0
            ):
                continue
            last_assistant = cast("AssistantMessage", msg)
            break

        if not last_assistant:
            return None

        text = ""
        for content in last_assistant.get("content") or []:
            if content.get("type") == "text":
                text += content.get("text") or ""

        return text.strip() or None

    # =========================================================================
    # Extension System
    # =========================================================================

    def createReplacedSessionContext(self) -> ReplacedSessionContext:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """创建替换会话后使用的命令上下文。"""
        # 源码克隆命令上下文并覆写两个发送方法；协议没有可变成员，运行时靠实例属性覆盖。
        context = cast("Any", self._extension_runner.create_command_context())
        context.sendMessage = lambda message, options=None: self.sendCustomMessage(
            message, options
        )
        context.sendUserMessage = lambda content, options=None: self.sendUserMessage(
            content, options
        )
        return cast("ReplacedSessionContext", context)

    def hasExtensionHandlers(self, event_type: str) -> bool:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """检查扩展是否对特定事件类型有处理器。"""
        return self._extension_runner.has_handlers(event_type)

    @property
    def extensionRunner(self) -> ExtensionRunner:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """获取 extension runner（用于设置 UI 上下文与错误处理器）。"""
        return self._extension_runner

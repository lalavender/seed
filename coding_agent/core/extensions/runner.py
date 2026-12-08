"""执行扩展并管理其生命周期。"""

import copy
import inspect
import sys
import traceback
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, TypedDict, cast

from agent.harness.session import SessionManager

from ...theme import Theme, theme
from ..prompting import BuildSystemPromptOptions
from ..runtime import ResourceDiagnostic
from ..workspace import KeybindingsConfig
from .types import (
    DEFAULT_STALE_CTX_MESSAGE,
    CompactOptions,
    ContextUsage,
    Extension,
    ExtensionActions,
    ExtensionCommandContext,
    ExtensionCommandContextActions,
    ExtensionContext,
    ExtensionContextActions,
    ExtensionError,
    ExtensionEvent,
    ExtensionFlag,
    ExtensionMode,
    ExtensionRuntime,
    ExtensionShortcut,
    ExtensionUIContext,
    ExtensionUIDialogOptions,
    ExtensionWidgetOptions,
    ForkHandlerOptions,
    InputEventResult,
    InputSource,
    LoadExtensionsResult,
    MessageEndEvent,
    MessageRenderer,
    NavigateTreeOptions,
    NewSessionHandlerOptions,
    ProjectTrustContext,
    ProjectTrustEvent,
    ProviderConfig,
    RegisteredCommand,
    RegisteredTool,
    ResolvedCommand,
    SessionShutdownEvent,
    SwitchSessionOptions,
    ToolCallEvent,
    ToolCallEventResult,
    ToolResultEvent,
    ToolResultEventResult,
    UserBashEvent,
    UserBashEventResult,
    WorkingIndicatorOptions,
)

if TYPE_CHECKING:
    from agent.types import AgentMessage
    from ai.types import ImageContent

    # 尚未移植；由 runner 在源码使用处惰性导入。
    from coding_agent.core.model_access import ModelRegistry, ProviderConfigInput

# 扩展快捷键与 keybindings.json 中的规范键绑定 id 竞争。
# 此处仅保留编辑器全局快捷键。选择器特定的绑定不保留。
RESERVED_KEYBINDINGS_FOR_EXTENSION_CONFLICTS = (
    "app.interrupt",
    "app.clear",
    "app.exit",
    "app.suspend",
    "app.thinking.cycle",
    "app.model.cycleForward",
    "app.model.cycleBackward",
    "app.model.select",
    "app.tools.expand",
    "app.thinking.toggle",
    "app.editor.external",
    "app.message.followUp",
    "tui.input.submit",
    "tui.select.confirm",
    "tui.select.cancel",
    "tui.input.copy",
    "tui.editor.deleteToLineEnd",
)

BuiltInKeyBindings = dict[str, dict[str, Any]]
"""``KeyId`` -> ``{"keybinding": str, "restrictOverride": bool}``."""


def build_builtin_keybindings(
    resolved_keybindings: KeybindingsConfig,
) -> BuiltInKeyBindings:
    builtin_keybindings: BuiltInKeyBindings = {}
    for keybinding, keys in resolved_keybindings.items():
        if keys is None:
            continue
        key_list = keys if isinstance(keys, list) else [keys]
        restrict_override = keybinding in RESERVED_KEYBINDINGS_FOR_EXTENSION_CONFLICTS
        for key in key_list:
            normalized_key = key.lower()
            # 若多个动作绑定同一按键，保留动作胜出，因此扩展无论迭代顺序如何
            # 都会被保留快捷键阻断。
            existing = builtin_keybindings.get(normalized_key)
            if (
                existing is not None
                and existing["restrictOverride"]
                and not restrict_override
            ):
                continue
            builtin_keybindings[normalized_key] = {
                "keybinding": keybinding,
                "restrictOverride": restrict_override,
            }
    return builtin_keybindings


class BeforeAgentStartCombinedResult(TypedDict, total=False):
    """所有 before_agent_start 处理器合并后的结果。"""

    messages: list[Any] | None
    systemPrompt: str | None


ExtensionErrorListener = Callable[[ExtensionError], None]

NewSessionHandler = Callable[..., Awaitable[dict[str, bool]]]
"""``(options?) -> Awaitable[{"cancelled": bool}]``."""

ForkHandler = Callable[..., Awaitable[dict[str, bool]]]
"""``(entryId, options?) -> Awaitable[{"cancelled": bool}]``."""

NavigateTreeHandler = Callable[..., Awaitable[dict[str, bool]]]
"""``(targetId, options?) -> Awaitable[{"cancelled": bool}]``."""

SwitchSessionHandler = Callable[..., Awaitable[dict[str, bool]]]
"""``(sessionPath, options?) -> Awaitable[{"cancelled": bool}]``."""

ReloadHandler = Callable[[], Awaitable[None]]

ShutdownHandler = Callable[[], None]


async def _call(handler: Callable[..., Any], event: Any, ctx: Any) -> Any:
    """调用可能为同步或异步的处理器，匹配 ``await handler(...)``。"""
    result = handler(event, ctx)
    if inspect.isawaitable(result):
        return await result
    return result


def _error_parts(error: BaseException) -> tuple[str, str | None]:
    """镜像 ``err instanceof Error ? err.message : String(err)``，加上堆栈。"""
    message = str(error) or type(error).__name__
    stack = "".join(traceback.format_exception(error)) if error.__traceback__ else None
    return message, stack


async def emit_session_shutdown_event(
    extension_runner: ExtensionRunner,
    event: SessionShutdownEvent,
) -> bool:
    """向扩展发出 ``session_shutdown`` 事件。

    若存在处理器则发出并返回 True，否则返回 False。
    """
    if extension_runner.has_handlers("session_shutdown"):
        await extension_runner.emit(event)
        return True
    return False


async def emit_project_trust_event(
    extensions_result: LoadExtensionsResult,
    event: ProjectTrustEvent,
    ctx: ProjectTrustContext,
) -> dict[str, Any]:
    """向扩展发出 ``project_trust`` 事件，返回 ``{result?, errors}``。"""
    errors: list[ExtensionError] = []
    for ext in extensions_result["extensions"]:
        # 单个扩展可为同一事件注册多个处理器。
        # 第一个返回 yes/no 的 project_trust 处理器胜出；undecided 会继续向后传递。
        handlers = ext["handlers"].get("project_trust")
        if not handlers:
            continue

        for handler in handlers:
            try:
                handler_result = await _call(handler, event, ctx)
                if handler_result["trusted"] == "undecided":
                    continue
                return {"result": handler_result, "errors": errors}
            except Exception as error:  # noqa: BLE001 - mirrors the upstream catch-all
                message, stack = _error_parts(error)
                errors.append(
                    {
                        "extensionPath": ext["path"],
                        "event": event["type"],
                        "error": message,
                        "stack": stack,
                    }
                )
    return {"errors": errors}


class _NoOpUIContext:
    """模式未提供 UI 时使用的 ``ExtensionUIContext``。"""

    async def select(
        self,
        title: str,
        options: list[str],
        opts: ExtensionUIDialogOptions | None = None,
    ) -> str | None:
        return None

    async def confirm(
        self, title: str, message: str, opts: ExtensionUIDialogOptions | None = None
    ) -> bool:
        return False

    async def input(
        self,
        title: str,
        placeholder: str | None = None,
        opts: ExtensionUIDialogOptions | None = None,
    ) -> str | None:
        return None

    def notify(self, message: str, type: str | None = None) -> None:
        return None

    def emitCustomEvent(  # noqa: N802 - 扩展 API/协议名
        self, custom_type: str, payload: dict[str, Any]
    ) -> None:
        return None

    def onTerminalInput(self, handler: Any) -> Callable[[], None]:  # noqa: N802 - 扩展 API/协议名
        return lambda: None

    def setStatus(self, key: str, text: str | None) -> None:  # noqa: N802 - 扩展 API/协议名
        return None

    def setWorkingMessage(self, message: str | None = None) -> None:  # noqa: N802 - 扩展 API/协议名
        return None

    def setWorkingVisible(self, visible: bool) -> None:  # noqa: N802 - 扩展 API/协议名
        return None

    def setWorkingIndicator(  # noqa: N802 - 扩展 API/协议名
        self, options: WorkingIndicatorOptions | None = None
    ) -> None:
        return None

    def setHiddenThinkingLabel(self, label: str | None = None) -> None:  # noqa: N802 - 扩展 API/协议名
        return None

    def setWidget(  # noqa: N802 - 扩展 API/协议名
        self, key: str, content: Any, options: ExtensionWidgetOptions | None = None
    ) -> None:
        return None

    def setFooter(self, factory: Any) -> None:  # noqa: N802 - 扩展 API/协议名
        return None

    def setHeader(self, factory: Any) -> None:  # noqa: N802 - 扩展 API/协议名
        return None

    def set_title(self, title: str) -> None:
        return None

    async def custom(self, factory: Any, options: dict[str, Any] | None = None) -> Any:
        return None

    def pasteToEditor(self, text: str) -> None:  # noqa: N802 - 扩展 API/协议名
        return None

    def setEditorText(self, text: str) -> None:  # noqa: N802 - 扩展 API/协议名
        return None

    def getEditorText(self) -> str:  # noqa: N802 - 扩展 API/协议名
        return ""

    async def editor(self, title: str, prefill: str | None = None) -> str | None:
        return None

    def addAutocompleteProvider(self, factory: Any) -> None:  # noqa: N802 - 扩展 API/协议名
        return None

    def setEditorComponent(self, factory: Any) -> None:  # noqa: N802 - 扩展 API/协议名
        return None

    def getEditorComponent(self) -> Any:  # noqa: N802 - 扩展 API/协议名
        return None

    @property
    def theme(self) -> Any:
        return theme

    def getAllThemes(self) -> list[dict[str, str | None]]:  # noqa: N802 - 扩展 API/协议名
        return []

    def getTheme(self, name: str) -> Any:  # noqa: N802 - 扩展 API/协议名
        return None

    def set_theme(self, theme: str | Theme) -> dict[str, Any]:  # noqa: N802 - 扩展 API/协议名
        return {"success": False, "error": "UI not available"}

    def getToolsExpanded(self) -> bool:  # noqa: N802 - 扩展 API/协议名
        return False

    def setToolsExpanded(self, expanded: bool) -> None:  # noqa: N802 - 扩展 API/协议名
        return None


no_op_ui_context: ExtensionUIContext = _NoOpUIContext()


class _ExtensionContext:
    """事件处理器与工具执行使用的 ``ExtensionContext``。

    上游使用对象字面量 getter；属性保持同样的惰性，因此通过
    ``bindCore``/``setUIContext`` 做出的变更会被反映出来。
    """

    def __init__(
        self,
        runner: ExtensionRunner,
        get_system_prompt: Callable[[], str] | None = None,
    ) -> None:
        self._runner = runner
        # 上游在上下文创建时捕获 ``const getModel = this.getModel``。
        self._getModel = runner.get_model
        self._getSystemPrompt = get_system_prompt or runner.getSystemPromptFn

    @property
    def ui(self) -> ExtensionUIContext:
        self._runner.assert_active()
        return self._runner.ui_context

    @property
    def mode(self) -> ExtensionMode:
        self._runner.assert_active()
        return self._runner.mode

    @property
    def hasUI(self) -> bool:  # noqa: N802 - 扩展 API/协议名
        self._runner.assert_active()
        return self._runner.hasUI()

    @property
    def cwd(self) -> str:
        self._runner.assert_active()
        return self._runner.cwd

    @property
    def sessionManager(self) -> SessionManager:  # noqa: N802 - 扩展 API/协议名
        self._runner.assert_active()
        return self._runner.sessionManager

    @property
    def modelRegistry(self) -> Any:  # noqa: N802 - 扩展 API/协议名
        self._runner.assert_active()
        return self._runner.modelRegistry

    @property
    def model(self) -> Any:
        self._runner.assert_active()
        return self._getModel()

    def isIdle(self) -> bool:  # noqa: N802 - 扩展 API/协议名
        self._runner.assert_active()
        return self._runner.isIdleFn()

    def isProjectTrusted(self) -> bool:  # noqa: N802 - 扩展 API/协议名
        self._runner.assert_active()
        return self._runner.isProjectTrustedFn()

    @property
    def signal(self) -> Any:
        self._runner.assert_active()
        return self._runner.getSignalFn()

    def abort(self) -> None:
        self._runner.assert_active()
        self._runner.abortFn()

    def hasPendingMessages(self) -> bool:  # noqa: N802 - 扩展 API/协议名
        self._runner.assert_active()
        return self._runner.hasPendingMessagesFn()

    def shutdown(self) -> None:
        self._runner.assert_active()
        self._runner.shutdownHandler()

    def getContextUsage(self) -> ContextUsage | None:  # noqa: N802 - 扩展 API/协议名
        self._runner.assert_active()
        return self._runner.getContextUsageFn()

    def compact(self, options: CompactOptions | None = None) -> None:
        self._runner.assert_active()
        self._runner.compactFn(options)

    def getSystemPrompt(self) -> str:  # noqa: N802 - 扩展 API/协议名
        self._runner.assert_active()
        return self._getSystemPrompt()


class _ExtensionCommandContext(_ExtensionContext):
    """命令处理器使用的 ``ExtensionCommandContext``（含会话控制方法）。"""

    def getSystemPromptOptions(self) -> BuildSystemPromptOptions:  # noqa: N802 - 扩展 API/协议名
        self._runner.assert_active()
        return self._runner.getSystemPromptOptionsFn()

    async def waitForIdle(self) -> None:  # noqa: N802 - 扩展 API/协议名
        self._runner.assert_active()
        return await self._runner.waitForIdleFn()

    async def newSession(  # noqa: N802 - 扩展 API/协议名
        self, options: NewSessionHandlerOptions | None = None
    ) -> dict[str, bool]:
        self._runner.assert_active()
        return await self._runner.newSessionHandler(options)

    async def fork(
        self,
        entryId: str,  # noqa: N803 - 扩展 API/协议名
        options: ForkHandlerOptions | None = None,
    ) -> dict[str, bool]:
        self._runner.assert_active()
        return await self._runner.forkHandler(entryId, options)

    async def navigateTree(  # noqa: N802 - 扩展 API/协议名
        self,
        targetId: str,  # noqa: N803 - 扩展 API/协议名
        options: NavigateTreeOptions | None = None,
    ) -> dict[str, bool]:
        self._runner.assert_active()
        return await self._runner.navigateTreeHandler(targetId, options)

    async def switchSession(  # noqa: N802 - 扩展 API/协议名
        self,
        sessionPath: str,  # noqa: N803 - 扩展 API/协议名
        options: SwitchSessionOptions | None = None,
    ) -> dict[str, bool]:
        self._runner.assert_active()
        return await self._runner.switchSessionHandler(sessionPath, options)

    async def reload(self) -> None:
        self._runner.assert_active()
        return await self._runner.reloadHandler()


class ExtensionRunner:
    """运行扩展处理器并管理其生命周期。"""

    def __init__(
        self,
        extensions: list[Extension],
        runtime: ExtensionRuntime,
        cwd: str,
        sessionManager: SessionManager,  # noqa: N803 - 扩展 API/协议名
        modelRegistry: ModelRegistry,  # noqa: N803 - 扩展 API/协议名
    ) -> None:
        self.extensions = extensions
        self.runtime = runtime
        self.ui_context: ExtensionUIContext = no_op_ui_context
        self.mode: ExtensionMode = "print"
        self.cwd = cwd
        self.sessionManager = sessionManager
        self.modelRegistry = modelRegistry
        self.errorListeners: set[ExtensionErrorListener] = set()
        self.get_model: Callable[[], Any] = lambda: None
        self.isIdleFn: Callable[[], bool] = lambda: True
        self.isProjectTrustedFn: Callable[[], bool] = lambda: True
        self.getSignalFn: Callable[[], Any] = lambda: None
        self.waitForIdleFn: Callable[[], Awaitable[None]] = _no_await
        self.abortFn: Callable[[], None] = lambda: None
        self.hasPendingMessagesFn: Callable[[], bool] = lambda: False
        self.getContextUsageFn: Callable[[], ContextUsage | None] = lambda: None
        self.compactFn: Callable[..., None] = lambda options=None: None
        self.getSystemPromptFn: Callable[[], str] = lambda: ""
        self.getSystemPromptOptionsFn: Callable[[], BuildSystemPromptOptions] = lambda: {
            "cwd": self.cwd
        }
        self.newSessionHandler: NewSessionHandler = _default_new_session
        self.forkHandler: ForkHandler = _default_fork
        self.navigateTreeHandler: NavigateTreeHandler = _default_navigate_tree
        self.switchSessionHandler: SwitchSessionHandler = _default_switch_session
        self.reloadHandler: ReloadHandler = _no_await
        self.shutdownHandler: ShutdownHandler = lambda: None
        self.shortcutDiagnostics: list[ResourceDiagnostic] = []
        self.commandDiagnostics: list[ResourceDiagnostic] = []
        self.staleMessage: str | None = None

    # ---------------------------------------------------------------- binding

    def bind_core(
        self,
        actions: ExtensionActions,
        context_actions: ExtensionContextActions,
        provider_actions: dict[str, Any] | None = None,
    ) -> None:
        # 将动作复制到共享运行时（所有扩展 API 都引用它）
        self.runtime.set_action("sendMessage", actions["sendMessage"])
        self.runtime.set_action("sendUserMessage", actions["sendUserMessage"])
        self.runtime.set_action("appendEntry", actions["appendEntry"])
        self.runtime.set_action("appendUsage", actions["appendUsage"])
        self.runtime.set_action("setSessionName", actions["setSessionName"])
        self.runtime.set_action("getSessionName", actions["getSessionName"])
        self.runtime.set_action("setLabel", actions["setLabel"])
        self.runtime.set_action("getActiveTools", actions["getActiveTools"])
        self.runtime.set_action("getAllTools", actions["getAllTools"])
        self.runtime.set_action("setActiveTools", actions["setActiveTools"])
        self.runtime.set_action("refreshTools", actions["refreshTools"])
        self.runtime.set_action("getCommands", actions["getCommands"])
        self.runtime.set_action("setModel", actions["setModel"])
        self.runtime.set_action("getThinkingLevel", actions["getThinkingLevel"])
        self.runtime.set_action("setThinkingLevel", actions["setThinkingLevel"])

        # 上下文动作（必需）
        self.get_model = context_actions["getModel"]
        self.isIdleFn = context_actions["isIdle"]
        self.isProjectTrustedFn = context_actions["isProjectTrusted"]
        self.getSignalFn = context_actions["getSignal"]
        self.abortFn = context_actions["abort"]
        self.hasPendingMessagesFn = context_actions["hasPendingMessages"]
        self.shutdownHandler = context_actions["shutdown"]
        self.getContextUsageFn = context_actions["getContextUsage"]
        self.compactFn = context_actions["compact"]
        self.getSystemPromptFn = context_actions["getSystemPrompt"]
        self.getSystemPromptOptionsFn = context_actions.get(
            "getSystemPromptOptions"
        ) or (lambda: {"cwd": self.cwd})

        # 刷新扩展加载期间排队的 provider 注册
        register_provider_action = (
            provider_actions.get("registerProvider") if provider_actions else None
        )
        for registration in self.runtime.get_pending_provider_registrations():
            try:
                if register_provider_action is not None:
                    register_provider_action(
                        registration["name"], registration["config"]
                    )
                else:
                    self.modelRegistry.register_provider(
                        registration["name"],
                        cast("ProviderConfigInput", registration["config"]),
                    )
            except Exception as err:  # noqa: BLE001 - mirrors the upstream catch-all
                message, stack = _error_parts(err)
                self.emit_error(
                    {
                        "extensionPath": registration["extensionPath"],
                        "event": "register_provider",
                        "error": message,
                        "stack": stack,
                    }
                )
        self.runtime.clear_pending_provider_registrations()

        # 从此时起，provider 的注册/注销立即生效，无需 /reload。
        unregister_provider_action = (
            provider_actions.get("unregisterProvider") if provider_actions else None
        )

        def registerProvider(  # noqa: N802 - 扩展 API/协议名
            name: str,
            config: ProviderConfig,
            extensionPath: str | None = None,  # noqa: N803 - 扩展 API/协议名
        ) -> None:
            if register_provider_action is not None:
                register_provider_action(name, config)
                return
            self.modelRegistry.register_provider(
                name, cast("ProviderConfigInput", config)
            )

        def unregisterProvider(name: str, extensionPath: str | None = None) -> None:  # noqa: N802, N803 - 扩展 API/协议名
            if unregister_provider_action is not None:
                unregister_provider_action(name)
                return
            self.modelRegistry.unregister_provider(name)

        self.runtime.registerProvider = registerProvider
        self.runtime.unregisterProvider = unregisterProvider

    def bind_command_context(
        self, actions: ExtensionCommandContextActions | None = None
    ) -> None:
        if actions is not None:
            self.waitForIdleFn = actions["waitForIdle"]
            self.newSessionHandler = actions["newSession"]
            self.forkHandler = actions["fork"]
            self.navigateTreeHandler = actions["navigateTree"]
            self.switchSessionHandler = actions["switchSession"]
            self.reloadHandler = actions["reload"]
            return

        self.waitForIdleFn = _no_await
        self.newSessionHandler = _default_new_session
        self.forkHandler = _default_fork
        self.navigateTreeHandler = _default_navigate_tree
        self.switchSessionHandler = _default_switch_session
        self.reloadHandler = _no_await

    def set_ui_context(
        self,
        ui_context: ExtensionUIContext | None = None,
        mode: ExtensionMode = "print",
    ) -> None:
        self.ui_context = ui_context if ui_context is not None else no_op_ui_context
        self.mode = mode

    def get_ui_context(self) -> ExtensionUIContext:
        return self.ui_context

    def hasUI(self) -> bool:  # noqa: N802 - 扩展 API/协议名
        return self.ui_context is not no_op_ui_context

    # ---------------------------------------------------------------- registries

    def get_extension_paths(self) -> list[str]:
        return [ext["path"] for ext in self.extensions]

    def get_all_registered_tools(self) -> list[RegisteredTool]:
        """获取所有扩展注册的工具（同名工具首次注册胜出）。"""
        tools_by_name: dict[str, RegisteredTool] = {}
        for ext in self.extensions:
            for tool in ext["tools"].values():
                name = tool["definition"]["name"]
                if name not in tools_by_name:
                    tools_by_name[name] = tool
        return list(tools_by_name.values())

    def get_tool_definition(self, tool_name: str) -> Any:
        """按名称获取工具定义；未找到时返回 None。"""
        for ext in self.extensions:
            tool = ext["tools"].get(tool_name)
            if tool is not None:
                return tool["definition"]
        return None

    def get_flags(self) -> dict[str, ExtensionFlag]:
        all_flags: dict[str, ExtensionFlag] = {}
        for ext in self.extensions:
            for name, flag in ext["flags"].items():
                if name not in all_flags:
                    all_flags[name] = flag
        return all_flags

    def set_flag_value(self, name: str, value: bool | str) -> None:
        self.runtime.set_flag_value(name, value)

    def get_flag_values(self) -> dict[str, bool | str]:
        return dict(self.runtime.get_flag_values())

    def get_shortcuts(
        self, resolved_keybindings: KeybindingsConfig
    ) -> dict[str, ExtensionShortcut]:
        self.shortcutDiagnostics = []
        builtin_keybindings = build_builtin_keybindings(resolved_keybindings)
        extension_shortcuts: dict[str, ExtensionShortcut] = {}

        def add_diagnostic(message: str, extensionPath: str) -> None:  # noqa: N803 - 扩展 API/协议名
            self.shortcutDiagnostics.append(
                {"type": "warning", "message": message, "path": extensionPath}
            )
            if not self.hasUI():
                print(message, file=sys.stderr)

        for ext in self.extensions:
            for key, shortcut in ext["shortcuts"].items():
                normalized_key = key.lower()

                built_in_keybinding = builtin_keybindings.get(normalized_key)
                if (
                    built_in_keybinding is not None
                    and built_in_keybinding["restrictOverride"] is True
                ):
                    add_diagnostic(
                        f"Extension shortcut '{key}' from {shortcut['extensionPath']} conflicts with built-in shortcut. Skipping.",
                        shortcut["extensionPath"],
                    )
                    continue

                if (
                    built_in_keybinding is not None
                    and built_in_keybinding["restrictOverride"] is False
                ):
                    add_diagnostic(
                        f"Extension shortcut conflict: '{key}' is built-in shortcut for "
                        f"{built_in_keybinding['keybinding']} and {shortcut['extensionPath']}. "
                        f"Using {shortcut['extensionPath']}.",
                        shortcut["extensionPath"],
                    )

                existing_extension_shortcut = extension_shortcuts.get(normalized_key)
                if existing_extension_shortcut is not None:
                    add_diagnostic(
                        f"Extension shortcut conflict: '{key}' registered by both "
                        f"{existing_extension_shortcut['extensionPath']} and {shortcut['extensionPath']}. "
                        f"Using {shortcut['extensionPath']}.",
                        shortcut["extensionPath"],
                    )
                extension_shortcuts[normalized_key] = shortcut
        return extension_shortcuts

    def get_shortcut_diagnostics(self) -> list[ResourceDiagnostic]:
        return self.shortcutDiagnostics

    # ---------------------------------------------------------------- lifecycle

    def invalidate(self, message: str = DEFAULT_STALE_CTX_MESSAGE) -> None:
        if not self.staleMessage:
            self.staleMessage = message
            self.runtime.invalidate(message)

    def assert_active(self) -> None:
        if self.staleMessage:
            raise RuntimeError(self.staleMessage)

    def on_error(self, listener: ExtensionErrorListener) -> Callable[[], None]:
        self.errorListeners.add(listener)
        return lambda: self.errorListeners.discard(listener)

    def emit_error(self, error: ExtensionError) -> None:
        for listener in self.errorListeners:
            listener(error)

    def has_handlers(self, event_type: str) -> bool:
        for ext in self.extensions:
            handlers = ext["handlers"].get(event_type)
            if handlers:
                return True
        return False

    def get_message_renderer(self, custom_type: str) -> MessageRenderer | None:
        for ext in self.extensions:
            renderer = ext["messageRenderers"].get(custom_type)
            if renderer is not None:
                return renderer
        return None

    def transform_markdown(self, text: str, surface: str) -> str:
        for ext in self.extensions:
            for transformer, options in ext["markdownTransformers"]:
                surfaces = options.get("messageTypes")
                if surfaces and surface not in surfaces:
                    continue
                text = transformer(text, {"surface": surface}) or text
        return text

    def get_entry_renderers(self) -> dict[str, Any]:
        renderers: dict[str, Any] = {}
        for ext in self.extensions:
            renderers.update(ext["entryRenderers"])
        return renderers

    def get_entry_renderer(self, custom_type: str) -> Any | None:
        for ext in self.extensions:
            renderer = ext["entryRenderers"].get(custom_type)
            if renderer is not None:
                return renderer
        return None

    def get_tool_renderer(self, tool_name: str) -> Any | None:
        for ext in self.extensions:
            renderer = ext["toolRenderers"].get(tool_name)
            if renderer is not None:
                return renderer
        return None

    def resolve_registered_commands(self) -> list[ResolvedCommand]:
        commands: list[RegisteredCommand] = []
        counts: dict[str, int] = {}

        for ext in self.extensions:
            for command in ext["commands"].values():
                commands.append(command)
                counts[command["name"]] = counts.get(command["name"], 0) + 1

        seen: dict[str, int] = {}
        taken_invocation_names: set[str] = set()
        resolved: list[ResolvedCommand] = []

        for command in commands:
            occurrence = seen.get(command["name"], 0) + 1
            seen[command["name"]] = occurrence

            invocation_name = (
                f"{command['name']}:{occurrence}"
                if counts.get(command["name"], 0) > 1
                else command["name"]
            )

            if invocation_name in taken_invocation_names:
                suffix = occurrence
                while True:
                    suffix += 1
                    invocation_name = f"{command['name']}:{suffix}"
                    if invocation_name not in taken_invocation_names:
                        break

            taken_invocation_names.add(invocation_name)
            resolved.append({**command, "invocationName": invocation_name})

        return resolved

    def get_registered_commands(self) -> list[ResolvedCommand]:
        self.commandDiagnostics = []
        return self.resolve_registered_commands()

    def get_command_diagnostics(self) -> list[ResourceDiagnostic]:
        return self.commandDiagnostics

    def get_command(self, name: str) -> ResolvedCommand | None:
        for command in self.resolve_registered_commands():
            if command["invocationName"] == name:
                return command
        return None

    def shutdown(self) -> None:
        """请求优雅关闭。由扩展工具与事件处理器调用。"""
        self.shutdownHandler()

    # ---------------------------------------------------------------- contexts

    def create_context(
        self, get_system_prompt: Callable[[], str] | None = None
    ) -> ExtensionContext:
        """为事件处理器与工具执行创建 ``ExtensionContext``。"""
        return _ExtensionContext(self, get_system_prompt)

    def create_command_context(self) -> ExtensionCommandContext:
        return _ExtensionCommandContext(self)

    def is_session_before_event(self, event: Any) -> bool:
        return event.get("type") in (
            "session_before_switch",
            "session_before_fork",
            "session_before_compact",
            "session_before_tree",
        )

    # ---------------------------------------------------------------- emission

    async def emit(self, event: ExtensionEvent) -> Any:
        ctx = self.create_context()
        result = None

        for ext in self.extensions:
            handlers = ext["handlers"].get(event["type"])
            if not handlers:
                continue

            for handler in handlers:
                try:
                    handler_result = await _call(handler, event, ctx)

                    if self.is_session_before_event(event) and handler_result:
                        result = handler_result
                        if result.get("cancel"):
                            return result
                except Exception as err:  # noqa: BLE001 - mirrors the upstream catch-all
                    message, stack = _error_parts(err)
                    self.emit_error(
                        {
                            "extensionPath": ext["path"],
                            "event": event["type"],
                            "error": message,
                            "stack": stack,
                        }
                    )

        return result

    async def emit_message_end(self, event: MessageEndEvent) -> AgentMessage | None:
        ctx = self.create_context()
        current_message = event["message"]
        modified = False

        for ext in self.extensions:
            handlers = ext["handlers"].get("message_end")
            if not handlers:
                continue

            for handler in handlers:
                try:
                    current_event = {**event, "message": current_message}
                    handler_result = await _call(handler, current_event, ctx)
                    if not handler_result or not handler_result.get("message"):
                        continue

                    if handler_result["message"].get("role") != current_message.get(
                        "role"
                    ):
                        self.emit_error(
                            {
                                "extensionPath": ext["path"],
                                "event": "message_end",
                                "error": "message_end handlers must return a message with the same role",
                            }
                        )
                        continue

                    current_message = handler_result["message"]
                    modified = True
                except Exception as err:  # noqa: BLE001 - mirrors the upstream catch-all
                    message, stack = _error_parts(err)
                    self.emit_error(
                        {
                            "extensionPath": ext["path"],
                            "event": "message_end",
                            "error": message,
                            "stack": stack,
                        }
                    )

        return current_message if modified else None

    async def emit_tool_result(
        self, event: ToolResultEvent
    ) -> ToolResultEventResult | None:
        ctx = self.create_context()
        current_event = {**event}
        modified = False

        for ext in self.extensions:
            handlers = ext["handlers"].get("tool_result")
            if not handlers:
                continue

            for handler in handlers:
                try:
                    handler_result = await _call(handler, current_event, ctx)
                    if not handler_result:
                        continue

                    if handler_result.get("content") is not None:
                        current_event["content"] = handler_result["content"]
                        modified = True
                    if handler_result.get("details") is not None:
                        current_event["details"] = handler_result["details"]
                        modified = True
                    if handler_result.get("isError") is not None:
                        current_event["isError"] = handler_result["isError"]
                        modified = True
                except Exception as err:  # noqa: BLE001 - mirrors the upstream catch-all
                    message, stack = _error_parts(err)
                    self.emit_error(
                        {
                            "extensionPath": ext["path"],
                            "event": "tool_result",
                            "error": message,
                            "stack": stack,
                        }
                    )

        if not modified:
            return None

        return {
            "content": current_event["content"],
            "details": current_event["details"],
            "isError": current_event["isError"],
        }

    async def emit_tool_call(self, event: ToolCallEvent) -> ToolCallEventResult | None:
        """询问扩展是否拦截本次工具调用。

        与其它 emit_* 不同，这里故意不捕获处理器异常：``tool_call`` 是权限钩子，
        抛出异常必须让调用失败（fail closed），由 ``agent_loop.prepare_tool_call``
        编码成工具错误结果。改成吞掉异常会让出错的拦截器放行工具。
        """
        ctx = self.create_context()
        result: ToolCallEventResult | None = None

        for ext in self.extensions:
            handlers = ext["handlers"].get("tool_call")
            if not handlers:
                continue

            for handler in handlers:
                handler_result = await _call(handler, event, ctx)

                if handler_result:
                    result = handler_result
                    if result.get("block"):
                        return result

        return result

    async def emit_user_bash(self, event: UserBashEvent) -> UserBashEventResult | None:
        ctx = self.create_context()

        for ext in self.extensions:
            handlers = ext["handlers"].get("user_bash")
            if not handlers:
                continue

            for handler in handlers:
                try:
                    handler_result = await _call(handler, event, ctx)
                    if handler_result:
                        return handler_result
                except Exception as err:  # noqa: BLE001 - mirrors the upstream catch-all
                    message, stack = _error_parts(err)
                    self.emit_error(
                        {
                            "extensionPath": ext["path"],
                            "event": "user_bash",
                            "error": message,
                            "stack": stack,
                        }
                    )

        return None

    async def emit_context(self, messages: list[AgentMessage]) -> list[AgentMessage]:
        ctx = self.create_context()
        current_messages = copy.deepcopy(messages)

        for ext in self.extensions:
            handlers = ext["handlers"].get("context")
            if not handlers:
                continue

            for handler in handlers:
                try:
                    event = {"type": "context", "messages": current_messages}
                    handler_result = await _call(handler, event, ctx)

                    if handler_result and handler_result.get("messages"):
                        current_messages = handler_result["messages"]
                except Exception as err:  # noqa: BLE001 - mirrors the upstream catch-all
                    message, stack = _error_parts(err)
                    self.emit_error(
                        {
                            "extensionPath": ext["path"],
                            "event": "context",
                            "error": message,
                            "stack": stack,
                        }
                    )

        return current_messages

    async def emit_before_provider_request(self, payload: Any) -> Any:
        ctx = self.create_context()
        current_payload = payload

        for ext in self.extensions:
            handlers = ext["handlers"].get("before_provider_request")
            if not handlers:
                continue

            for handler in handlers:
                try:
                    event = {
                        "type": "before_provider_request",
                        "payload": current_payload,
                    }
                    handler_result = await _call(handler, event, ctx)
                    if handler_result is not None:
                        current_payload = handler_result
                except Exception as err:  # noqa: BLE001 - mirrors the upstream catch-all
                    message, stack = _error_parts(err)
                    self.emit_error(
                        {
                            "extensionPath": ext["path"],
                            "event": "before_provider_request",
                            "error": message,
                            "stack": stack,
                        }
                    )

        return current_payload

    async def emit_before_agent_start(
        self,
        prompt: str,
        images: list[ImageContent] | None,
        system_prompt: str,
        system_prompt_options: BuildSystemPromptOptions,
    ) -> BeforeAgentStartCombinedResult | None:
        current_system_prompt = system_prompt

        def getSystemPrompt() -> str:  # noqa: N802 - 扩展 API/协议名
            self.assert_active()
            return current_system_prompt

        ctx = self.create_context(getSystemPrompt)
        messages: list[Any] = []
        system_prompt_modified = False

        for ext in self.extensions:
            handlers = ext["handlers"].get("before_agent_start")
            if not handlers:
                continue

            for handler in handlers:
                try:
                    event = {
                        "type": "before_agent_start",
                        "prompt": prompt,
                        "images": images,
                        "systemPrompt": current_system_prompt,
                        "systemPromptOptions": system_prompt_options,
                    }
                    handler_result = await _call(handler, event, ctx)

                    if handler_result:
                        if handler_result.get("message"):
                            messages.append(handler_result["message"])
                        if handler_result.get("systemPrompt") is not None:
                            current_system_prompt = handler_result["systemPrompt"]
                            system_prompt_modified = True
                except Exception as err:  # noqa: BLE001 - mirrors the upstream catch-all
                    message, stack = _error_parts(err)
                    self.emit_error(
                        {
                            "extensionPath": ext["path"],
                            "event": "before_agent_start",
                            "error": message,
                            "stack": stack,
                        }
                    )

        if messages or system_prompt_modified:
            return BeforeAgentStartCombinedResult(
                messages=messages if messages else None,
                systemPrompt=current_system_prompt if system_prompt_modified else None,
            )

        return None

    async def emit_resources_discover(
        self,
        cwd: str,
        reason: str,
    ) -> dict[str, Any]:
        ctx = self.create_context()
        skill_paths: list[dict[str, Any]] = []
        prompt_paths: list[dict[str, Any]] = []
        theme_paths: list[dict[str, Any]] = []

        for ext in self.extensions:
            handlers = ext["handlers"].get("resources_discover")
            if not handlers:
                continue

            for handler in handlers:
                try:
                    event = {"type": "resources_discover", "cwd": cwd, "reason": reason}
                    handler_result = await _call(handler, event, ctx)

                    if handler_result and handler_result.get("skillPaths"):
                        skill_paths.extend(
                            {"path": path, "extensionPath": ext["path"]}
                            for path in handler_result["skillPaths"]
                        )
                    if handler_result and handler_result.get("promptPaths"):
                        prompt_paths.extend(
                            {"path": path, "extensionPath": ext["path"]}
                            for path in handler_result["promptPaths"]
                        )
                    if handler_result and handler_result.get("themePaths"):
                        theme_paths.extend(
                            {"path": path, "extensionPath": ext["path"]}
                            for path in handler_result["themePaths"]
                        )
                except Exception as err:  # noqa: BLE001 - mirrors the upstream catch-all
                    message, stack = _error_parts(err)
                    self.emit_error(
                        {
                            "extensionPath": ext["path"],
                            "event": "resources_discover",
                            "error": message,
                            "stack": stack,
                        }
                    )

        return {
            "skillPaths": skill_paths,
            "promptPaths": prompt_paths,
            "themePaths": theme_paths,
        }

    async def emit_input(
        self,
        text: str,
        images: list[ImageContent] | None,
        source: InputSource,
        streaming_behavior: str | None = None,
    ) -> InputEventResult:
        """发出 input 事件。转换链式传递，"handled" 短路返回。"""
        ctx = self.create_context()
        current_text = text
        current_images = images

        for ext in self.extensions:
            for handler in ext["handlers"].get("input") or []:
                try:
                    event = {
                        "type": "input",
                        "text": current_text,
                        "images": current_images,
                        "source": source,
                        "streamingBehavior": streaming_behavior,
                    }
                    result = await _call(handler, event, ctx)
                    if result and result.get("action") == "handled":
                        return result
                    if result and result.get("action") == "transform":
                        current_text = result["text"]
                        if result.get("images") is not None:
                            current_images = result["images"]
                except Exception as err:  # noqa: BLE001 - mirrors the upstream catch-all
                    message, stack = _error_parts(err)
                    self.emit_error(
                        {
                            "extensionPath": ext["path"],
                            "event": "input",
                            "error": message,
                            "stack": stack,
                        }
                    )
        if current_text != text or current_images is not images:
            return {
                "action": "transform",
                "text": current_text,
                "images": current_images,
            }
        return {"action": "continue"}


async def _no_await() -> None:
    return None


async def _default_new_session(
    options: dict[str, Any] | None = None,
) -> dict[str, bool]:
    return {"cancelled": False}


async def _default_fork(
    entry_id: str, options: dict[str, Any] | None = None
) -> dict[str, bool]:
    return {"cancelled": False}


async def _default_navigate_tree(
    target_id: str, options: dict[str, Any] | None = None
) -> dict[str, bool]:
    return {"cancelled": False}


async def _default_switch_session(
    session_path: str, options: dict[str, Any] | None = None
) -> dict[str, bool]:
    return {"cancelled": False}

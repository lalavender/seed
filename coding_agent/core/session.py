"""会话运行时、SDK 与凭据存储。"""

import os
import shutil
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Literal, Required, TypedDict, cast

from agent.agent import Agent
from agent.harness.session import SessionManager
from agent.types import AgentMessage
from ai.env_api_keys import AMBIENT_AUTH_MARKER, get_env_api_key
from ai.model.thinking import clamp_thinking_level
from ai.types import Model, ModelThinkingLevel

from ..app_config import DEFAULT_THINKING_LEVEL, get_agent_dir
from ..utils.paths import resolve_path
from .agent_session import AgentSession
from .extensions.runner import emit_session_shutdown_event
from .model_access import (
    AuthStorage,
    ModelRegistry,
    ProviderConfigInput,
    format_no_models_available_message,
    merge_provider_attribution_headers,
)
from .model_resolution import find_initial_model
from .resources import (
    DefaultResourceLoader,
    DefaultResourceLoaderOptions,
    ResourceLoader,
    ResourceLoaderReloadOptions,
)
from .runtime import convert_to_llm
from .settings import SettingsManager
from .tools import (
    ToolName,
)
from .workspace import (
    assert_session_cwd_exists,
    get_default_session_dir,
    resolve_default_session_dir,
)

if TYPE_CHECKING:
    from .agent_session import AgentSession
    from .extensions import (
        LoadExtensionsResult,
        ProjectTrustContext,
        ReplacedSessionContext,
        SessionStartEvent,
    )


class CreateAgentSessionRuntimeResult(TypedDict, total=False):
    """运行时创建返回的结果。

    调用方获得创建的会话、其 cwd 绑定的服务，以及设置期间收集的所有诊断。
    前三个字段是 ``CreateAgentSessionResult`` 的表面（内联保留，而非继承 ``sdk`` 中的类型，
    以免形成模块导入循环）。
    """

    # From CreateAgentSessionResult
    session: AgentSession
    extensionsResult: LoadExtensionsResult
    modelFallbackMessage: str | None

    services: AgentSessionServices
    diagnostics: list[AgentSessionRuntimeDiagnostic]


class CreateAgentSessionRuntimeOptions(TypedDict, total=False):
    """`:data:`CreateAgentSessionRuntimeFactory` 的输入。"""

    cwd: Required[str]
    agentDir: Required[str]
    sessionManager: Required[SessionManager]
    sessionStartEvent: SessionStartEvent
    projectTrustContext: ProjectTrustContext


CreateAgentSessionRuntimeFactory = Callable[
    [CreateAgentSessionRuntimeOptions],
    Awaitable[CreateAgentSessionRuntimeResult],
]


class SessionImportFileNotFoundError(RuntimeError):
    """当 /import 引用的 JSONL 文件路径不存在时抛出。"""

    file_path: str

    def __init__(self, file_path: str) -> None:
        super().__init__(f"File not found: {file_path}")
        self.name = "SessionImportFileNotFoundError"
        self.file_path = file_path


def extract_user_message_text(content: str | list[dict[str, Any]]) -> str:
    """将用户消息的文本部分展平为单个字符串。"""
    if isinstance(content, str):
        return content

    return "".join(
        part["text"]
        for part in content
        if part.get("type") == "text" and isinstance(part.get("text"), str)
    )


class AgentSessionRuntime:
    """拥有当前 AgentSession 及其 cwd 绑定服务。

    会话替换方法先拆解当前运行时，再创建并应用下一个运行时。
    创建失败时错误传播给调用方；调用方负责面向用户的错误处理。
    """

    def __init__(
        self,
        _session: AgentSession,
        _services: AgentSessionServices,
        create_runtime: CreateAgentSessionRuntimeFactory,
        _diagnostics: list[AgentSessionRuntimeDiagnostic] | None = None,
        _model_fallback_message: str | None = None,
    ) -> None:
        self._callbacks: dict[str, Callable[..., Any] | None] = {}
        self._state: dict[str, Any] = {
            "session": _session,
            "services": _services,
        }
        self.create_runtime = create_runtime
        self._diagnostics: list[AgentSessionRuntimeDiagnostic] = _diagnostics or []
        self._model_fallback_message = _model_fallback_message

    # ------------------------------------------------------------------
    # State access
    # ------------------------------------------------------------------

    @property
    def services(self) -> AgentSessionServices:
        return cast("AgentSessionServices", self._state["services"])

    @property
    def session(self) -> AgentSession:
        return cast("AgentSession", self._state["session"])

    @property
    def cwd(self) -> str:
        return cast("AgentSessionServices", self._state["services"])["cwd"]

    @property
    def diagnostics(self) -> list[AgentSessionRuntimeDiagnostic]:
        return self._diagnostics

    @property
    def model_fallback_message(self) -> str | None:
        return self._model_fallback_message

    def set_rebind_session(
        self, rebind_session: Callable[[AgentSession], Awaitable[None]] | None = None
    ) -> None:
        self._callbacks["rebind_session"] = rebind_session

    def set_before_session_invalidate(
        self, before_session_invalidate: Callable[[], None] | None = None
    ) -> None:
        """设置一个同步回调，在 ``session_shutdown`` 处理器结束后、当前会话失效前运行。

        用于宿主拥有的 UI 拆解，且不得让出事件循环，
        例如在旧扩展上下文变陈旧前拆离扩展提供的 TUI 组件。
        """
        self._callbacks["before_session_invalidate"] = before_session_invalidate

    # ------------------------------------------------------------------
    # Session replacement
    # ------------------------------------------------------------------

    async def _emit_before_switch(
        self,
        reason: Literal["new", "resume"],
        target_session_file: str | None = None,
    ) -> dict[str, bool]:
        runner = self.session.extensionRunner
        if not runner.has_handlers("session_before_switch"):
            return {"cancelled": False}

        result = await runner.emit(
            {
                "type": "session_before_switch",
                "reason": reason,
                "targetSessionFile": target_session_file,
            }
        )
        return {"cancelled": bool(result) and result.get("cancel") is True}

    async def _emit_before_fork(
        self,
        entry_id: str,
        options: dict[str, Any],
    ) -> dict[str, bool]:
        runner = self.session.extensionRunner
        if not runner.has_handlers("session_before_fork"):
            return {"cancelled": False}

        result = await runner.emit(
            {
                "type": "session_before_fork",
                "entryId": entry_id,
                **options,
            }
        )
        return {"cancelled": bool(result) and result.get("cancel") is True}

    async def _teardown_current(
        self,
        reason: Literal["quit", "reload", "new", "resume", "fork"],
        target_session_file: str | None = None,
    ) -> None:
        await emit_session_shutdown_event(
            self.session.extensionRunner,
            {
                "type": "session_shutdown",
                "reason": reason,
                "targetSessionFile": target_session_file,
            },
        )
        before_session_invalidate = self._callbacks.get("before_session_invalidate")
        if before_session_invalidate is not None:
            before_session_invalidate()
        self.session.dispose()

    def _apply(self, result: CreateAgentSessionRuntimeResult) -> None:
        self._state.update(
            {"session": result["session"], "services": result["services"]}
        )
        self._diagnostics = result["diagnostics"]
        self._model_fallback_message = result.get("modelFallbackMessage")

    async def _finish_session_replacement(
        self,
        with_session: Callable[[ReplacedSessionContext], Awaitable[None]] | None = None,
    ) -> None:
        rebind_session = self._callbacks.get("rebind_session")
        if rebind_session is not None:
            await rebind_session(self.session)
        if with_session:
            await with_session(self.session.createReplacedSessionContext())

    async def switch_session(
        self,
        session_path: str,
        options: dict[str, Any] | None = None,
    ) -> dict[str, bool]:
        options = options or {}
        before_result = await self._emit_before_switch("resume", session_path)
        if before_result["cancelled"]:
            return before_result

        previous_session_file = self.session.sessionFile
        session_manager = SessionManager.open(
            session_path,
            None,
            options.get("cwdOverride"),
            default_session_dir=resolve_default_session_dir(
                session_path,
                options.get("cwdOverride") or self.cwd,
                self.services["agentDir"],
            ),
        )
        assert_session_cwd_exists(session_manager, self.cwd)
        await self._teardown_current("resume", session_manager.get_session_file())
        runtime_options: CreateAgentSessionRuntimeOptions = {
            "cwd": session_manager.get_cwd(),
            "agentDir": self.services["agentDir"],
            "sessionManager": session_manager,
            "sessionStartEvent": {
                "type": "session_start",
                "reason": "resume",
                "previousSessionFile": previous_session_file,
            },
        }
        factory = options.get("projectTrustContextFactory")
        if factory is not None:
            runtime_options["projectTrustContext"] = factory(session_manager.get_cwd())
        self._apply(await self.create_runtime(runtime_options))
        await self._finish_session_replacement(options.get("withSession"))
        return {"cancelled": False}

    async def new_session(
        self, options: dict[str, Any] | None = None
    ) -> dict[str, bool]:
        options = options or {}
        before_result = await self._emit_before_switch("new")
        if before_result["cancelled"]:
            return before_result

        previous_session_file = self.session.sessionFile
        session_dir = self.session.sessionManager.get_session_dir()
        session_manager = (
            SessionManager.create(self.cwd, session_dir)
            if self.session.sessionManager.is_persisted()
            else SessionManager.in_memory(self.cwd)
        )
        if options.get("parentSession"):
            session_manager.new_session({"parentSession": options["parentSession"]})

        await self._teardown_current("new", session_manager.get_session_file())
        self._apply(
            await self.create_runtime(
                {
                    "cwd": self.cwd,
                    "agentDir": self.services["agentDir"],
                    "sessionManager": session_manager,
                    "sessionStartEvent": {
                        "type": "session_start",
                        "reason": "new",
                        "previousSessionFile": previous_session_file,
                    },
                }
            )
        )
        if options.get("setup"):
            await options["setup"](self.session.sessionManager)
            self.session.agent.set_messages(
                self.session.sessionManager.build_session_context()["messages"]
            )
        await self._finish_session_replacement(options.get("withSession"))
        return {"cancelled": False}

    async def fork(
        self,
        entry_id: str,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        options = options or {}
        position = options.get("position") or "before"
        before_result = await self._emit_before_fork(entry_id, {"position": position})
        if before_result["cancelled"]:
            return {"cancelled": True}
        target_leaf_id: str | None
        selected_text: str | None = None

        selected_entry = self.session.sessionManager.get_entry(entry_id)
        if selected_entry is None:
            raise RuntimeError("Invalid entry ID for forking")

        if position == "at":
            target_leaf_id = selected_entry["id"]
        else:
            if (
                selected_entry["type"] != "message"
                or selected_entry["message"]["role"] != "user"
            ):
                raise RuntimeError("Invalid entry ID for forking")
            target_leaf_id = selected_entry.get("parentId")
            selected_text = extract_user_message_text(
                selected_entry["message"]["content"]
            )

        previous_session_file = self.session.sessionFile
        if self.session.sessionManager.is_persisted():
            current_session_file = self.session.sessionFile
            if not current_session_file:
                raise RuntimeError("Persisted session is missing a session file")
            session_dir = self.session.sessionManager.get_session_dir()
            if not target_leaf_id:
                session_manager = SessionManager.create(self.cwd, session_dir)
                session_manager.new_session({"parentSession": current_session_file})
                await self._teardown_current("fork", session_manager.get_session_file())
                self._apply(
                    await self.create_runtime(
                        {
                            "cwd": self.cwd,
                            "agentDir": self.services["agentDir"],
                            "sessionManager": session_manager,
                            "sessionStartEvent": {
                                "type": "session_start",
                                "reason": "fork",
                                "previousSessionFile": previous_session_file,
                            },
                        }
                    )
                )
                await self._finish_session_replacement(options.get("withSession"))
                return {"cancelled": False, "selectedText": selected_text}

            session_manager = SessionManager.open(current_session_file, session_dir)
            forked_session_path = session_manager.create_branched_session(
                target_leaf_id
            )
            if not forked_session_path:
                raise RuntimeError("Failed to create forked session")
            await self._teardown_current("fork", session_manager.get_session_file())
            self._apply(
                await self.create_runtime(
                    {
                        "cwd": session_manager.get_cwd(),
                        "agentDir": self.services["agentDir"],
                        "sessionManager": session_manager,
                        "sessionStartEvent": {
                            "type": "session_start",
                            "reason": "fork",
                            "previousSessionFile": previous_session_file,
                        },
                    }
                )
            )
            await self._finish_session_replacement(options.get("withSession"))
            return {"cancelled": False, "selectedText": selected_text}

        session_manager = self.session.sessionManager
        if not target_leaf_id:
            parent_session = self.session.sessionFile
            session_manager.new_session(
                {"parentSession": parent_session} if parent_session else None
            )
        else:
            session_manager.create_branched_session(target_leaf_id)
        await self._teardown_current("fork", session_manager.get_session_file())
        self._apply(
            await self.create_runtime(
                {
                    "cwd": self.cwd,
                    "agentDir": self.services["agentDir"],
                    "sessionManager": session_manager,
                    "sessionStartEvent": {
                        "type": "session_start",
                        "reason": "fork",
                        "previousSessionFile": previous_session_file,
                    },
                }
            )
        )
        await self._finish_session_replacement(options.get("withSession"))
        return {"cancelled": False, "selectedText": selected_text}

    async def import_from_jsonl(
        self, input_path: str, cwd_override: str | None = None
    ) -> dict[str, bool]:
        """导入会话 JSONL 文件，并将运行时状态切换到导入的会话。

        被 ``session_before_switch`` 取消时返回 ``{"cancelled": True}``，
        否则返回 ``{"cancelled": False}``。

        输入路径不存在时抛出 :class:`SessionImportFileNotFoundError`；
        导入会话的 cwd 无法解析且未提供覆盖时抛出 :class:`MissingSessionCwdError`。
        """
        resolved_path = resolve_path(input_path)
        if not os.path.exists(resolved_path):
            raise SessionImportFileNotFoundError(resolved_path)

        session_dir = self.session.sessionManager.get_session_dir()
        if not os.path.exists(session_dir):
            os.makedirs(session_dir, exist_ok=True)

        destination_path = os.path.join(session_dir, os.path.basename(resolved_path))
        before_result = await self._emit_before_switch("resume", destination_path)
        if before_result["cancelled"]:
            return before_result

        previous_session_file = self.session.sessionFile
        if os.path.abspath(destination_path) != resolved_path:
            shutil.copyfile(resolved_path, destination_path)

        session_manager = SessionManager.open(
            destination_path, session_dir, cwd_override
        )
        assert_session_cwd_exists(session_manager, self.cwd)
        await self._teardown_current("resume", session_manager.get_session_file())
        self._apply(
            await self.create_runtime(
                {
                    "cwd": session_manager.get_cwd(),
                    "agentDir": self.services["agentDir"],
                    "sessionManager": session_manager,
                    "sessionStartEvent": {
                        "type": "session_start",
                        "reason": "resume",
                        "previousSessionFile": previous_session_file,
                    },
                }
            )
        )
        await self._finish_session_replacement()
        return {"cancelled": False}

    async def dispose(self) -> None:
        await emit_session_shutdown_event(
            self.session.extensionRunner,
            {
                "type": "session_shutdown",
                "reason": "quit",
            },
        )
        before_session_invalidate = self._callbacks.get("before_session_invalidate")
        if before_session_invalidate is not None:
            before_session_invalidate()
        self.session.dispose()


async def create_agent_session_runtime(
    create_runtime: CreateAgentSessionRuntimeFactory,
    options: CreateAgentSessionRuntimeOptions,
) -> AgentSessionRuntime:
    """从运行时工厂与初始会话目标创建初始运行时。

    同一工厂保存在返回的 AgentSessionRuntime 上，供后续 /new、/resume、/fork 与导入流程复用。
    """
    assert_session_cwd_exists(options["sessionManager"], options["cwd"])
    result = await create_runtime(options)
    return AgentSessionRuntime(
        result["session"],
        result["services"],
        create_runtime,
        result["diagnostics"],
        result.get("modelFallbackMessage"),
    )


if TYPE_CHECKING:
    from agent.types import ThinkingLevel
    from ai.types import Model

    from .extensions import SessionStartEvent, ToolDefinition


class AgentSessionRuntimeDiagnostic(TypedDict, total=False):
    """Non-fatal issue collected while creating services or sessions.

    Runtime creation returns diagnostics to the caller instead of printing or
    exiting. The app layer decides whether warnings should be shown and whether
    errors should abort startup.
    """

    type: Literal["info", "warning", "error"]
    message: str


ResourceLoaderOptionsInput = DefaultResourceLoaderOptions


class CreateAgentSessionServicesOptions(TypedDict, total=False):
    """Inputs for creating cwd-bound runtime services.

    These services are recreated whenever the effective session cwd changes.
    CLI-provided resource paths should be resolved to absolute paths before they
    reach this function, so later cwd switches do not reinterpret them.
    """

    cwd: Required[str]
    agentDir: Required[str]
    authStorage: AuthStorage
    settingsManager: SettingsManager
    modelRegistry: ModelRegistry
    extensionFlagValues: dict[str, bool | str]
    resourceLoaderOptions: ResourceLoaderOptionsInput
    resourceLoaderReloadOptions: ResourceLoaderReloadOptions | None


class CreateAgentSessionFromServicesOptions(TypedDict, total=False):
    """Inputs for creating an AgentSession from already-created services.

    Use this after services exist and any cwd-bound model/tool/session options
    have been resolved against those services.
    """

    services: AgentSessionServices
    sessionManager: SessionManager
    sessionStartEvent: SessionStartEvent | None
    model: Model | None
    thinkingLevel: ThinkingLevel | None
    scopedModels: (
        list[dict[str, Any]] | None
    )  # {"model": Model, "thinkingLevel": ThinkingLevel}
    tools: list[str] | None
    excludeTools: list[str] | None
    noTools: Literal["all", "builtin"] | None
    customTools: list[ToolDefinition] | None


class AgentSessionServices(TypedDict, total=False):
    """Coherent cwd-bound runtime services for one effective session cwd.

    This is infrastructure only. The AgentSession itself is created separately so
    session options can be resolved against these services first.
    """

    cwd: Required[str]
    agentDir: Required[str]
    authStorage: Required[AuthStorage]
    settingsManager: Required[SettingsManager]
    modelRegistry: Required[ModelRegistry]
    resourceLoader: Required[ResourceLoader]
    diagnostics: list[AgentSessionRuntimeDiagnostic]


def _error_message(error: BaseException) -> str:
    return str(error)


def apply_extension_flag_values(
    resource_loader: ResourceLoader,
    extension_flag_values: dict[str, bool | str] | None,
) -> list[AgentSessionRuntimeDiagnostic]:
    """Apply CLI extension flag values to a loaded extension runtime."""
    if extension_flag_values is None:
        return []

    diagnostics: list[AgentSessionRuntimeDiagnostic] = []
    extensions_result = resource_loader.get_extensions()
    registered_flags: dict[str, dict[str, str]] = {}
    for extension in extensions_result["extensions"]:
        for name, flag in (extension.get("flags") or {}).items():
            registered_flags[name] = {"type": flag.get("type") or ""}

    unknown_flags: list[str] = []
    for name, value in extension_flag_values.items():
        flag = registered_flags.get(name)
        if flag is None:
            unknown_flags.append(name)
            continue
        if flag["type"] == "boolean":
            extensions_result["runtime"].set_flag_value(name, True)
            continue
        if isinstance(value, str):
            extensions_result["runtime"].set_flag_value(name, value)
            continue
        diagnostics.append(
            {
                "type": "error",
                "message": f'Extension flag "--{name}" requires a value',
            }
        )

    if unknown_flags:
        suffix = "" if len(unknown_flags) == 1 else "s"
        diagnostics.append(
            {
                "type": "error",
                "message": f"Unknown option{suffix}: "
                + ", ".join(f"--{name}" for name in unknown_flags),
            }
        )

    return diagnostics


async def create_agent_session_services(
    options: CreateAgentSessionServicesOptions,
) -> AgentSessionServices:
    """Create cwd-bound runtime services.

    Returns services plus diagnostics. It does not create an AgentSession.
    """
    cwd = resolve_path(options.get("cwd") or os.getcwd())
    agent_dir_option = options.get("agentDir")
    agent_dir = resolve_path(agent_dir_option) if agent_dir_option else get_agent_dir()
    auth_storage = options.get("authStorage") or AuthStorage.create(
        os.path.join(agent_dir, "auth.json")
    )
    settings_manager = options.get("settingsManager") or SettingsManager.create(
        cwd, agent_dir
    )
    model_registry = options.get("modelRegistry") or ModelRegistry.create(
        auth_storage, os.path.join(agent_dir, "models.json")
    )
    resource_loader_options: dict[str, Any] = dict(
        options.get("resourceLoaderOptions") or {}
    )
    resource_loader_options.update(
        {
            "cwd": cwd,
            "agentDir": agent_dir,
            "settingsManager": settings_manager,
        }
    )
    resource_loader = DefaultResourceLoader(
        cast("DefaultResourceLoaderOptions", resource_loader_options)
    )
    await resource_loader.reload(options.get("resourceLoaderReloadOptions"))

    diagnostics: list[AgentSessionRuntimeDiagnostic] = []
    extensions_result = resource_loader.get_extensions()
    for registration in extensions_result[
        "runtime"
    ].get_pending_provider_registrations():
        name = registration["name"]
        config = registration["config"]
        extension_path = registration.get("extensionPath")
        try:
            # 扩展注册的 ProviderConfig 与内部输入类型同构，字段名由扩展契约决定。
            model_registry.register_provider(name, cast(ProviderConfigInput, config))
        except Exception as error:  # noqa: BLE001 - mirrors the source's catch
            diagnostics.append(
                {
                    "type": "error",
                    "message": f'Extension "{extension_path}" error: {_error_message(error)}',
                }
            )
    extensions_result["runtime"].clear_pending_provider_registrations()
    diagnostics.extend(
        apply_extension_flag_values(resource_loader, options.get("extensionFlagValues"))
    )

    return {
        "cwd": cwd,
        "agentDir": agent_dir,
        "authStorage": auth_storage,
        "settingsManager": settings_manager,
        "modelRegistry": model_registry,
        "resourceLoader": resource_loader,
        "diagnostics": diagnostics,
    }


async def create_agent_session_from_services(
    options: CreateAgentSessionFromServicesOptions,
) -> CreateAgentSessionResult:
    """Create an AgentSession from previously created services.

    This keeps session creation separate from service creation so callers can
    resolve model, thinking, tools, and other session inputs against the target
    cwd before constructing the session.
    """
    services = options["services"]
    return await create_agent_session(
        {
            "cwd": services["cwd"],
            "agentDir": services["agentDir"],
            "authStorage": services["authStorage"],
            "settingsManager": services["settingsManager"],
            "modelRegistry": services["modelRegistry"],
            "resourceLoader": services["resourceLoader"],
            "sessionManager": options["sessionManager"],
            "model": options.get("model"),
            "thinkingLevel": options.get("thinkingLevel"),
            "scopedModels": options.get("scopedModels"),
            "tools": options.get("tools"),
            "excludeTools": options.get("excludeTools"),
            "noTools": options.get("noTools"),
            "customTools": options.get("customTools"),
            "sessionStartEvent": options.get("sessionStartEvent"),
        }
    )


if TYPE_CHECKING:
    from agent.types import ThinkingLevel

    from .extensions import (
        LoadExtensionsResult,
        SessionStartEvent,
        ToolDefinition,
    )


class CreateAgentSessionOptions(TypedDict, total=False):
    """Options for :func:`create_agent_session`."""

    #: Working directory for project-local discovery. Default: ``os.getcwd()``
    cwd: str
    #: Global config directory. Default: ``~/.seed/agent``
    agentDir: str

    #: Auth storage for credentials. Default: ``AuthStorage.create(agentDir/auth.json)``
    authStorage: AuthStorage
    #: Model registry. Default: ``ModelRegistry.create(authStorage, agentDir/models.json)``
    modelRegistry: ModelRegistry

    #: Model to use. Default: from settings, else first available
    model: Model | None
    #: Thinking level. Default: from settings, else 'medium' (clamped to model capabilities)
    thinkingLevel: ThinkingLevel | None
    #: Models available for cycling (Ctrl+P in interactive mode)
    scopedModels: (
        list[dict[str, Any]] | None
    )  # {"model": Model, "thinkingLevel": ThinkingLevel}

    #: Optional default tool suppression mode when no explicit allowlist is provided.
    #:
    #: - "all": start with no tools enabled
    #: - "builtin": disable the default built-in tools (read, bash, edit, write)
    #:   but keep extension/custom tools enabled
    noTools: Literal["all", "builtin"] | None
    #: Optional allowlist of tool names.
    #:
    #: When omitted, seed enables the default built-in tools (read, bash, edit, write)
    #: and leaves extension/custom tools enabled unless ``noTools`` changes that default.
    #: When provided, only the listed tool names are enabled.
    tools: list[str] | None
    #: Optional denylist of tool names to disable. Applies after ``tools`` when both are provided.
    excludeTools: list[str] | None
    #: Custom tools to register (in addition to built-in tools).
    customTools: list[ToolDefinition] | None

    #: Resource loader. When omitted, DefaultResourceLoader is used.
    resourceLoader: ResourceLoader | None

    #: 会话管理器；默认在 cwd 对应的默认会话目录中创建。
    sessionManager: SessionManager

    #: Settings manager. Default: ``SettingsManager.create(cwd, agentDir)``
    settingsManager: SettingsManager
    #: Session start event metadata for extension runtime startup.
    sessionStartEvent: SessionStartEvent | None


class CreateAgentSessionResult(TypedDict, total=False):
    """Result from :func:`create_agent_session`."""

    #: The created session
    session: AgentSession
    #: Extensions result (for UI context setup in interactive mode)
    extensionsResult: LoadExtensionsResult
    #: Warning if session was restored with a different model than saved
    modelFallbackMessage: str | None


def get_default_agent_dir() -> str:
    """Global config directory used when no explicit agent dir is given."""
    return get_agent_dir()


def _convert_to_llm_with_block_images(
    messages: list[AgentMessage], settings_manager: SettingsManager
) -> list[dict[str, Any]]:
    """``convert_to_llm`` wrapper that filters images when ``blockImages`` is enabled."""
    converted: list[dict[str, Any]] = cast(
        list[dict[str, Any]], convert_to_llm(messages)
    )
    # Check setting dynamically so mid-session changes take effect
    if not settings_manager.get_block_images():
        return converted
    # Filter out ImageContent from all messages, replacing with text placeholder
    result: list[dict[str, Any]] = []
    for msg in converted:
        if msg.get("role") in ("user", "toolResult"):
            content = msg.get("content")
            if isinstance(content, list):
                has_images = any(part.get("type") == "image" for part in content)
                if has_images:
                    filtered_content = [
                        {"type": "text", "text": "Image reading is disabled."}
                        if part.get("type") == "image"
                        else part
                        for part in content
                    ]
                    # Dedupe consecutive "Image reading is disabled." texts
                    filtered_content = [
                        part
                        for index, part in enumerate(filtered_content)
                        if not (
                            part.get("type") == "text"
                            and part.get("text") == "Image reading is disabled."
                            and index > 0
                            and filtered_content[index - 1].get("type") == "text"
                            and filtered_content[index - 1].get("text")
                            == "Image reading is disabled."
                        )
                    ]
                    result.append({**msg, "content": filtered_content})
                    continue
        result.append(msg)
    return result


async def create_agent_session(
    options: CreateAgentSessionOptions | None = None,
) -> CreateAgentSessionResult:
    """Create an AgentSession with the specified options.

    Example (minimal)::

        result = await create_agent_session()
        session = result["session"]

    Example (full control)::

        loader = DefaultResourceLoader({
            "cwd": os.getcwd(),
            "agentDir": get_agent_dir(),
            "settingsManager": SettingsManager.create(),
        })
        await loader.reload()
        result = await create_agent_session({
            "model": myModel,
            "tools": ["read", "bash"],
            "resourceLoader": loader,
            "sessionManager": SessionManager.in_memory(),
        })
    """
    options = options or {}
    cwd = resolve_path(
        options.get("cwd")
        or (
            options["sessionManager"].get_cwd()
            if options.get("sessionManager")
            else None
        )
        or os.getcwd()
    )
    agent_dir_option = options.get("agentDir")
    agent_dir = (
        resolve_path(agent_dir_option) if agent_dir_option else get_default_agent_dir()
    )
    resource_loader = options.get("resourceLoader")

    # Use provided or create AuthStorage and ModelRegistry
    auth_path = (
        os.path.join(agent_dir, "auth.json") if options.get("agentDir") else None
    )
    models_path = (
        os.path.join(agent_dir, "models.json") if options.get("agentDir") else None
    )
    auth_storage = options.get("authStorage") or AuthStorage.create(auth_path)
    model_registry = options.get("modelRegistry") or ModelRegistry.create(
        auth_storage, models_path
    )

    settings_manager = options.get("settingsManager") or SettingsManager.create(
        cwd, agent_dir
    )
    session_manager = options.get("sessionManager") or SessionManager.create(
        cwd, get_default_session_dir(cwd, agent_dir)
    )

    if not resource_loader:
        resource_loader = DefaultResourceLoader(
            {"cwd": cwd, "agentDir": agent_dir, "settingsManager": settings_manager}
        )
        await resource_loader.reload()

    # Check if session has existing data to restore
    existing_session = session_manager.build_session_context()
    has_existing_session = len(existing_session["messages"]) > 0
    has_thinking_entry = any(
        entry["type"] == "thinking_level_change"
        for entry in session_manager.get_branch()
    )

    model = options.get("model")
    model_fallback_message: str | None = None

    # If session has data, try to restore model from it
    saved_model = existing_session.get("model")
    if not model and has_existing_session and saved_model:
        restored_model = model_registry.find(
            saved_model["provider"], saved_model["modelId"]
        )
        if restored_model is not None and model_registry.has_configured_auth(
            restored_model
        ):
            model = cast("Model", restored_model)
        if not model:
            model_fallback_message = f"Could not restore model {saved_model['provider']}/{saved_model['modelId']}"

    # If still no model, use find_initial_model (checks settings default, then provider defaults)
    if not model:
        result = await find_initial_model(
            {
                "scopedModels": [],
                "isContinuing": has_existing_session,
                "defaultProvider": settings_manager.get_default_provider(),
                "defaultModelId": settings_manager.get_default_model(),
                "defaultThinkingLevel": settings_manager.get_default_thinking_level(),
                "modelRegistry": model_registry,
            }
        )
        model = cast("Model | None", result.get("model"))
        if not model:
            model_fallback_message = format_no_models_available_message()
        elif model_fallback_message:
            model_fallback_message += f". Using {model['provider']}/{model['id']}"

    thinking_level = options.get("thinkingLevel")

    # If session has data, restore thinking level from it
    if thinking_level is None and has_existing_session:
        thinking_level = (
            existing_session["thinkingLevel"]
            if has_thinking_entry
            else (
                settings_manager.get_default_thinking_level() or DEFAULT_THINKING_LEVEL
            )
        )

    # Fall back to settings default
    if thinking_level is None:
        thinking_level = (
            settings_manager.get_default_thinking_level() or DEFAULT_THINKING_LEVEL
        )

    # 三条来源（options / 会话恢复 / 设置默认）给的都是任意字符串，先在边界收窄。
    thinking_level = cast("ModelThinkingLevel", thinking_level)

    # 限制到模型能力范围；没有模型时思考级别固定为 off。
    # 不写成三元：那会把 clamp 的实参挪到别的列，basedpyright 按列匹配的历史诊断会重新暴露。
    if not model:  # noqa: SIM108
        thinking_level = "off"
    else:
        thinking_level = clamp_thinking_level(cast("Model", model), thinking_level)

    default_active_tool_names: list[ToolName] = ["read", "bash", "edit", "write"]
    tools = options.get("tools")
    allowed_tool_names = (
        tools
        if tools is not None
        else ([] if options.get("noTools") == "all" else None)
    )
    excluded_tool_names = options.get("excludeTools")
    excluded_tool_name_set = (
        set(excluded_tool_names) if excluded_tool_names is not None else None
    )
    if tools is not None:
        candidate_tool_names = list(tools)
    elif options.get("noTools"):
        candidate_tool_names = []
    else:
        candidate_tool_names = list(default_active_tool_names)
    initial_active_tool_names = [
        name
        for name in candidate_tool_names
        if not excluded_tool_name_set or name not in excluded_tool_name_set
    ]

    extension_runner_ref: dict[str, Any] = {"current": None}

    async def stream_fn(model_: Any, context: Any, stream_options: Any = None) -> Any:
        auth = await model_registry.get_api_key_and_headers(model_)
        if not auth.get("ok"):
            raise RuntimeError(auth.get("error") or "")
        env = (
            {**(auth.get("env") or {}), **((stream_options or {}).get("env") or {})}
            if auth.get("env") or (stream_options and stream_options.get("env"))
            else None
        )
        api_key = auth.get("apiKey")
        if api_key is None:
            env_api_key = get_env_api_key(model_["provider"], env)
            if env_api_key and env_api_key != AMBIENT_AUTH_MARKER:
                api_key = env_api_key
        provider_retry_settings = settings_manager.get_provider_retry_settings()
        http_idle_timeout_ms = settings_manager.get_http_idle_timeout_ms()
        # SDKs treat timeout=0 as 0ms (immediate timeout), not "no timeout".
        # Use max int32 to effectively disable the timeout.
        effective_timeout_ms = (
            2147483647 if http_idle_timeout_ms == 0 else http_idle_timeout_ms
        )
        option_timeout_ms = (stream_options or {}).get("timeoutMs")
        timeout_ms = (
            option_timeout_ms
            if option_timeout_ms is not None
            else (
                provider_retry_settings.get("timeoutMs")
                if provider_retry_settings.get("timeoutMs") is not None
                else effective_timeout_ms
            )
        )
        option_web_socket_timeout_ms = (stream_options or {}).get(
            "websocketConnectTimeoutMs"
        )
        websocket_connect_timeout_ms = (
            option_web_socket_timeout_ms
            if option_web_socket_timeout_ms is not None
            else settings_manager.get_web_socket_connect_timeout_ms()
        )
        option_max_retries = (stream_options or {}).get("maxRetries")
        max_retries = (
            option_max_retries
            if option_max_retries is not None
            else provider_retry_settings.get("maxRetries")
        )
        option_max_retry_delay_ms = (stream_options or {}).get("maxRetryDelayMs")
        max_retry_delay_ms = (
            option_max_retry_delay_ms
            if option_max_retry_delay_ms is not None
            else provider_retry_settings.get("maxRetryDelayMs")
        )
        return model_registry.dispatcher.dispatch_stream_simple(
            model_,
            context,
            {
                **(stream_options or {}),
                "apiKey": api_key,
                "env": env,
                "timeoutMs": timeout_ms,
                "websocketConnectTimeoutMs": websocket_connect_timeout_ms,
                "maxRetries": max_retries,
                "maxRetryDelayMs": max_retry_delay_ms,
                "headers": merge_provider_attribution_headers(
                    model_,
                    settings_manager,
                    (stream_options or {}).get("sessionId"),
                    auth.get("headers"),
                    (stream_options or {}).get("headers"),
                ),
            },
        )

    async def on_payload(payload: Any, _model: Any = None) -> Any:
        runner = extension_runner_ref.get("current")
        if not runner or not runner.has_handlers("before_provider_request"):
            return payload
        return await runner.emit_before_provider_request(payload)

    async def on_response(response: Any, _model: Any = None) -> None:
        runner = extension_runner_ref.get("current")
        if not runner or not runner.has_handlers("after_provider_response"):
            return
        await runner.emit(
            {
                "type": "after_provider_response",
                "status": response.get("status"),
                "headers": response.get("headers"),
            }
        )

    async def transform_context(
        messages: list[AgentMessage], _signal: object = None
    ) -> list[AgentMessage]:
        runner = extension_runner_ref.get("current")
        if not runner:
            return messages
        return await runner.emit_context(messages)

    agent = Agent(
        {
            "initialState": {
                "systemPrompt": "",
                "model": model,
                "thinkingLevel": thinking_level,
                "tools": [],
            },
            "convertToLlm": lambda messages: _convert_to_llm_with_block_images(
                messages, settings_manager
            ),
            "streamFn": stream_fn,
            "onPayload": on_payload,
            "onResponse": on_response,
            "sessionId": session_manager.get_session_id(),
            "transformContext": transform_context,
            "steeringMode": settings_manager.get_steering_mode(),
            "followUpMode": settings_manager.get_follow_up_mode(),
            "transport": settings_manager.get_transport(),
            "thinkingBudgets": settings_manager.get_thinking_budgets(),
            "maxRetryDelayMs": settings_manager.get_provider_retry_settings().get(
                "maxRetryDelayMs"
            ),
        }
    )

    # Restore messages if session has existing data
    if has_existing_session:
        agent.set_messages(existing_session["messages"])
        if not has_thinking_entry:
            session_manager.append_thinking_level_change(thinking_level)
    else:
        # Save initial model and thinking level for new sessions so they can be restored on resume
        if model:
            session_manager.append_model_change(model["provider"], model["id"])
        session_manager.append_thinking_level_change(thinking_level)

    session = AgentSession(
        {
            "agent": agent,
            "sessionManager": session_manager,
            "settingsManager": settings_manager,
            "cwd": cwd,
            "scopedModels": options.get("scopedModels"),
            "resourceLoader": resource_loader,
            "customTools": options.get("customTools"),
            "modelRegistry": model_registry,
            "initialActiveToolNames": initial_active_tool_names,
            "allowedToolNames": allowed_tool_names,
            "excludedToolNames": excluded_tool_names,
            "extensionRunnerRef": extension_runner_ref,
            "sessionStartEvent": options.get("sessionStartEvent"),
        }
    )
    extensions_result = resource_loader.get_extensions()

    return {
        "session": session,
        "extensionsResult": extensions_result,
        "modelFallbackMessage": model_fallback_message,
    }


class ApiKeyCredential(TypedDict, total=False):
    type: str  # "api_key"
    key: str
    env: dict[str, str]

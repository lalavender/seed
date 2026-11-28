"""会话运行时与替换流程。"""

import os
import shutil
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Literal, Required, TypedDict

from agent.harness.session import SessionManager

from ..utils.paths import resolve_path
from .agent_session_services import (
    AgentSessionRuntimeDiagnostic,
    AgentSessionServices,
    CreateAgentSessionFromServicesOptions,  # noqa: F401 - sdk.py 经 * 重新导出
    CreateAgentSessionServicesOptions,  # noqa: F401 - sdk.py 经 * 重新导出
    create_agent_session_from_services,  # noqa: F401 - sdk.py 经 * 重新导出
    create_agent_session_services,  # noqa: F401 - sdk.py 经 * 重新导出
)
from .extensions.runner import emit_session_shutdown_event
from .session_cwd import assert_session_cwd_exists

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
"""为给定 cwd 与会话管理器创建完整运行时。

工厂闭包捕获进程全局固定输入，为实际 cwd 重建 cwd 绑定服务，
基于这些服务解析会话选项，最后创建 AgentSession。
"""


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
        self.rebind_session: Callable[[AgentSession], Awaitable[None]] | None = None
        self.before_session_invalidate: Callable[[], None] | None = None
        self._session = _session
        self._services = _services
        self.create_runtime = create_runtime
        self._diagnostics: list[AgentSessionRuntimeDiagnostic] = _diagnostics or []
        self._model_fallback_message = _model_fallback_message

    # ------------------------------------------------------------------
    # State access
    # ------------------------------------------------------------------

    @property
    def services(self) -> AgentSessionServices:
        return self._services

    @property
    def session(self) -> AgentSession:
        return self._session

    @property
    def cwd(self) -> str:
        return self._services["cwd"]

    @property
    def diagnostics(self) -> list[AgentSessionRuntimeDiagnostic]:
        return self._diagnostics

    @property
    def model_fallback_message(self) -> str | None:
        return self._model_fallback_message

    def set_rebind_session(
        self, rebind_session: Callable[[AgentSession], Awaitable[None]] | None = None
    ) -> None:
        self.rebind_session = rebind_session

    def set_before_session_invalidate(
        self, before_session_invalidate: Callable[[], None] | None = None
    ) -> None:
        """设置一个同步回调，在 ``session_shutdown`` 处理器结束后、当前会话失效前运行。

        用于宿主拥有的 UI 拆解，且不得让出事件循环，
        例如在旧扩展上下文变陈旧前拆离扩展提供的 TUI 组件。
        """
        self.before_session_invalidate = before_session_invalidate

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
        if self.before_session_invalidate:
            self.before_session_invalidate()
        self.session.dispose()

    def _apply(self, result: CreateAgentSessionRuntimeResult) -> None:
        self._session = result["session"]
        self._services = result["services"]
        self._diagnostics = result["diagnostics"]
        self._model_fallback_message = result.get("modelFallbackMessage")

    async def _finish_session_replacement(
        self,
        with_session: Callable[[ReplacedSessionContext], Awaitable[None]] | None = None,
    ) -> None:
        if self.rebind_session:
            await self.rebind_session(self.session)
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
            session_path, None, options.get("cwdOverride")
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
            self.session.agent.state.messages = (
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
        if self.before_session_invalidate:
            self.before_session_invalidate()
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

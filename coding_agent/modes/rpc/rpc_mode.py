"""RPC mode: headless JSON stdin/stdout protocol.

Used for embedding the agent in other applications. Receives commands as JSON on
stdin, outputs events and responses as JSON on stdout.

Protocol:
- Commands: JSON objects with a ``type`` field, optional ``id`` for correlation
- Responses: JSON objects with ``type: "response"``, ``command``, ``success``, and
  optional ``data``/``error``
- Events: AgentSessionEvent objects streamed as they occur
- Extension UI: Extension UI requests are emitted, the client responds with
  ``extension_ui_response``

- ``crypto.randomUUID()`` -> ``uuid.uuid4()``.
- ``process.exit`` -> ``sys.exit`` (unwinds to the CLI instead of hard-exiting).
- ``process.stdin`` has no ``end`` event, so the stdin proxy handed to
  ``attach_jsonl_line_reader`` reports EOF and triggers ``shutdown()``.
- ``process.stdin.pause()`` has no Python equivalent and is a no-op.
- The object literal returned by ``create_extension_ui_context`` is the class
  ``_RpcExtensionUIContext`` so the port's ``ExtensionUIContext`` protocol holds.
"""

import asyncio
import json
import signal as signal_module
import sys
import uuid
from collections.abc import Callable
from typing import Any, cast

from agent.harness.session import list_sessions_from_dir
from coding_agent.theme import Theme, theme

from ...core.custom_models import (
    CustomModelsError,
    delete_custom_provider,
    save_custom_model,
)
from ...core.extensions import (
    ExtensionUIContext,
    ExtensionUIDialogOptions,
    ExtensionWidgetOptions,
    WorkingIndicatorOptions,
)
from ...core.resources import (
    DefaultResourceLoader,
    PluginList,
    ResourceKind,
    ResourceScope,
    add_skill_resource,
    delete_plugin_resource,
    list_plugin_resources,
    set_plugin_resource_enabled,
)
from ...core.runtime import (
    flush_raw_stdout,
    take_over_stdout,
    wait_for_raw_stdout_backpressure,
    write_raw_stdout,
)
from ...core.session import AgentSessionRuntime
from ...core.settings import ProjectTrustStore
from ...utils.shell import kill_tracked_detached_children
from .desktop_rpc import (
    auth_status_data,
    hello_data,
    list_sessions_data,
    model_catalog_data,
    model_catalog_update_data,
    session_messages_data,
    test_model_data,
    trust_data,
)
from .jsonl import attach_jsonl_line_reader, serialize_json_line
from .rpc_types import (
    RpcCommand,
    RpcExtensionUIResponse,
    RpcResponse,
    RpcSlashCommand,
)

#: Distinguishes an omitted ``data`` field from an explicit ``data: null``.
_UNSET: Any = object()

PendingExtensionRequest = tuple[
    Callable[[RpcExtensionUIResponse], None],
    Callable[[BaseException], None],
]


def _compact(fields: dict[str, Any]) -> dict[str, Any]:
    """Drop ``None`` values, mirroring how ``JSON.stringify`` drops ``undefined``."""
    return {key: value for key, value in fields.items() if value is not None}


def _signal_name(signal_number: int) -> str:
    """Return the ``NodeJS.Signals``-style name of a signal number."""
    try:
        return signal_module.Signals(signal_number).name
    except ValueError:
        return str(signal_number)


class _RpcExtensionUIContext:
    """Extension UI context that speaks the RPC protocol.

    Mirrors ``create_extension_ui_context`` in the source; a class is needed because
    the port's ``ExtensionUIContext`` is a protocol, not a dict of closures.
    """

    def __init__(
        self,
        output: Callable[[Any], None],
        pending_extension_requests: dict[str, PendingExtensionRequest],
    ) -> None:
        self._output = output
        self._pending_extension_requests = pending_extension_requests

    async def _create_dialog_promise(
        self,
        opts: ExtensionUIDialogOptions | None,
        default_value: Any,
        request: dict[str, Any],
        parse_response: Callable[[RpcExtensionUIResponse], Any],
    ) -> Any:
        """Helper for dialog methods with signal/timeout support."""
        opts = opts or {}
        signal = opts.get("signal")
        if signal is not None and getattr(signal, "aborted", False):
            return default_value

        id = str(uuid.uuid4())
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        timeout_handle: asyncio.TimerHandle | None = None

        def cleanup() -> None:
            nonlocal timeout_handle
            if timeout_handle is not None:
                timeout_handle.cancel()
                timeout_handle = None
            if signal is not None:
                signal.remove_event_listener("abort", on_abort)
            self._pending_extension_requests.pop(id, None)

        def on_abort() -> None:
            cleanup()
            if not future.done():
                future.set_result(default_value)

        if signal is not None:
            signal.add_event_listener("abort", on_abort, True)

        timeout = opts.get("timeout")
        if timeout:

            def on_timeout() -> None:
                cleanup()
                if not future.done():
                    future.set_result(default_value)

            timeout_handle = loop.call_later(timeout / 1000, on_timeout)

        def resolve(response: RpcExtensionUIResponse) -> None:
            cleanup()
            if not future.done():
                future.set_result(parse_response(response))

        def reject(error: BaseException) -> None:
            if not future.done():
                future.set_exception(error)

        self._pending_extension_requests[id] = (resolve, reject)
        self._output(_compact({"type": "extension_ui_request", "id": id, **request}))
        return await future

    async def select(
        self,
        title: str,
        options: list[str],
        opts: ExtensionUIDialogOptions | None = None,
    ) -> str | None:
        def parse(response: RpcExtensionUIResponse) -> str | None:
            if response.get("cancelled"):
                return None
            return response.get("value")

        return await self._create_dialog_promise(
            opts,
            None,
            {
                "method": "select",
                "title": title,
                "options": options,
                "timeout": (opts or {}).get("timeout"),
            },
            parse,
        )

    async def confirm(
        self, title: str, message: str, opts: ExtensionUIDialogOptions | None = None
    ) -> bool:
        def parse(response: RpcExtensionUIResponse) -> bool:
            if response.get("cancelled"):
                return False
            return bool(response.get("confirmed", False))

        return await self._create_dialog_promise(
            opts,
            False,
            {
                "method": "confirm",
                "title": title,
                "message": message,
                "timeout": (opts or {}).get("timeout"),
            },
            parse,
        )

    async def input(
        self,
        title: str,
        placeholder: str | None = None,
        opts: ExtensionUIDialogOptions | None = None,
    ) -> str | None:
        def parse(response: RpcExtensionUIResponse) -> str | None:
            if response.get("cancelled"):
                return None
            return response.get("value")

        return await self._create_dialog_promise(
            opts,
            None,
            {
                "method": "input",
                "title": title,
                "placeholder": placeholder,
                "timeout": (opts or {}).get("timeout"),
            },
            parse,
        )

    def notify(self, message: str, type: str | None = None) -> None:
        # Fire and forget - no response needed
        self._output(
            _compact(
                {
                    "type": "extension_ui_request",
                    "id": str(uuid.uuid4()),
                    "method": "notify",
                    "message": message,
                    "notifyType": type,
                }
            )
        )

    def emitCustomEvent(  # noqa: N802 - ExtensionUIContext 协议方法名
        self, custom_type: str, payload: dict[str, Any]
    ) -> None:
        """向客户端发送自定义结构化事件，未知 custom_type 由客户端忽略。"""
        self._output(
            _compact(
                {
                    "type": "extension_ui_request",
                    "id": str(uuid.uuid4()),
                    "method": "customEvent",
                    "customType": custom_type,
                    "payload": payload,
                }
            )
        )

    def onTerminalInput(self, handler: Any = None) -> Callable[[], None]:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Raw terminal input not supported in RPC mode
        return lambda: None

    def setStatus(self, key: str, text: str | None) -> None:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Fire and forget - no response needed
        self._output(
            _compact(
                {
                    "type": "extension_ui_request",
                    "id": str(uuid.uuid4()),
                    "method": "setStatus",
                    "statusKey": key,
                    "statusText": text,
                }
            )
        )

    def setWorkingMessage(self, message: str | None = None) -> None:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Working message not supported in RPC mode - requires TUI loader access
        pass

    def setWorkingVisible(self, visible: bool) -> None:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Working visibility not supported in RPC mode - requires TUI loader access
        pass

    def setWorkingIndicator(  # noqa: N802 - ExtensionUIContext 协议方法名
        self, options: WorkingIndicatorOptions | None = None
    ) -> None:
        # Working indicator customization not supported in RPC mode - requires TUI loader access
        pass

    def setHiddenThinkingLabel(self, label: str | None = None) -> None:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Hidden thinking label not supported in RPC mode - requires TUI message rendering access
        pass

    def setWidget(  # noqa: N802 - ExtensionUIContext 协议方法名
        self, key: str, content: Any, options: ExtensionWidgetOptions | None = None
    ) -> None:
        # Only support string arrays in RPC mode - factory functions are ignored
        if content is None or isinstance(content, (list, tuple)):
            self._output(
                _compact(
                    {
                        "type": "extension_ui_request",
                        "id": str(uuid.uuid4()),
                        "method": "setWidget",
                        "widgetKey": key,
                        "widgetLines": list(content) if content is not None else None,
                        "widgetPlacement": (options or {}).get("placement"),
                    }
                )
            )
        # Component factories are not supported in RPC mode - would need TUI access

    def setFooter(self, factory: Any = None) -> None:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Custom footer not supported in RPC mode - requires TUI access
        pass

    def setHeader(self, factory: Any = None) -> None:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Custom header not supported in RPC mode - requires TUI access
        pass

    def set_title(self, title: str) -> None:
        # Fire and forget - host can implement terminal title control
        self._output(
            {
                "type": "extension_ui_request",
                "id": str(uuid.uuid4()),
                "method": "setTitle",
                "title": title,
            }
        )

    async def custom(
        self, factory: Any = None, options: dict[str, Any] | None = None
    ) -> Any:
        # Custom UI not supported in RPC mode
        return None

    def pasteToEditor(self, text: str) -> None:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Paste handling not supported in RPC mode - falls back to setEditorText
        self.setEditorText(text)

    def setEditorText(self, text: str) -> None:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Fire and forget - host can implement editor control
        self._output(
            {
                "type": "extension_ui_request",
                "id": str(uuid.uuid4()),
                "method": "set_editor_text",
                "text": text,
            }
        )

    def getEditorText(self) -> str:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Synchronous method can't wait for RPC response
        # Host should track editor state locally if needed
        return ""

    async def editor(self, title: str, prefill: str | None = None) -> str | None:
        id = str(uuid.uuid4())
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()

        def resolve(response: RpcExtensionUIResponse) -> None:
            if future.done():
                return
            if response.get("cancelled"):
                future.set_result(None)
            else:
                future.set_result(response.get("value"))

        def reject(error: BaseException) -> None:
            if not future.done():
                future.set_exception(error)

        self._pending_extension_requests[id] = (resolve, reject)
        self._output(
            _compact(
                {
                    "type": "extension_ui_request",
                    "id": id,
                    "method": "editor",
                    "title": title,
                    "prefill": prefill,
                }
            )
        )
        return await future

    def addAutocompleteProvider(self, factory: Any = None) -> None:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Autocomplete provider composition is not supported in RPC mode
        pass

    def setEditorComponent(self, factory: Any = None) -> None:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Custom editor components not supported in RPC mode
        pass

    def getEditorComponent(self) -> Any:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Custom editor components not supported in RPC mode
        return None

    @property
    def theme(self) -> Theme:
        return theme

    def getAllThemes(self) -> list[Any]:  # noqa: N802 - ExtensionUIContext 协议方法名
        return []

    def getTheme(self, name: str) -> Theme | None:  # noqa: N802 - ExtensionUIContext 协议方法名
        return None

    def set_theme(self, theme: str | Theme) -> dict[str, Any]:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Theme switching not supported in RPC mode
        return {"success": False, "error": "Theme switching not supported in RPC mode"}

    def getToolsExpanded(self) -> bool:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Tool expansion not supported in RPC mode - no TUI
        return False

    def setToolsExpanded(self, expanded: bool) -> None:  # noqa: N802 - ExtensionUIContext 协议方法名
        # Tool expansion not supported in RPC mode - no TUI
        pass


class _StdinLineSource:
    """``sys.stdin`` proxy that reports EOF so the mode can shut down.

    The source listens for ``process.stdin``'s ``end`` event; Python text streams
    have none, so the EOF seen by the JSONL reader stands in for it.
    """

    __slots__ = ("_ended", "_on_end", "_stream")

    def __init__(self, stream: Any, on_end: Callable[[], None]) -> None:
        self._stream = stream
        self._on_end = on_end
        self._ended = False

    def readline(self, *args: Any, **kwargs: Any) -> str:
        line = self._stream.readline(*args, **kwargs)
        if not line and not self._ended:
            self._ended = True
            self._on_end()
        return line


async def run_rpc_mode(runtime_host: AgentSessionRuntime) -> None:
    """Run in RPC mode.

    Listens for JSON commands on stdin, outputs events and responses on stdout.
    """
    take_over_stdout()
    loop = asyncio.get_running_loop()
    session = runtime_host.session
    unsubscribe: Callable[[], None] | None = None
    unsubscribe_backpressure: Callable[[], None] | None = None

    def output(obj: Any) -> None:
        write_raw_stdout(serialize_json_line(obj))

    def success(id: str | None, command: str, data: Any = _UNSET) -> RpcResponse:
        response: dict[str, Any] = {}
        if id is not None:
            response["id"] = id
        response["type"] = "response"
        response["command"] = command
        response["success"] = True
        if data is not _UNSET:
            response["data"] = data
        return cast("RpcResponse", response)

    def error(id: str | None, command: str | None, message: str) -> RpcResponse:
        response: dict[str, Any] = {}
        if id is not None:
            response["id"] = id
        response["type"] = "response"
        if command is not None:
            response["command"] = command
        response["success"] = False
        response["error"] = message
        return cast("RpcResponse", response)

    # Pending extension UI requests waiting for response
    pending_extension_requests: dict[str, PendingExtensionRequest] = {}

    # Shutdown request flag
    shutdown_requested = False
    shutting_down = False
    signal_cleanup_handlers: list[Callable[[], None]] = []

    def create_extension_ui_context() -> ExtensionUIContext:
        return _RpcExtensionUIContext(output, pending_extension_requests)

    async def rebind_session() -> None:
        nonlocal session, unsubscribe, unsubscribe_backpressure

        session = runtime_host.session

        async def wait_for_idle() -> None:
            await session.agent.wait_for_idle()

        async def new_session(options: dict[str, Any] | None = None) -> dict[str, Any]:
            return await runtime_host.new_session(options)

        async def fork(
            entry_id: str, fork_options: dict[str, Any] | None = None
        ) -> dict[str, bool]:
            result = await runtime_host.fork(entry_id, fork_options)
            return {"cancelled": result["cancelled"]}

        async def navigate_tree(
            target_id: str, options: dict[str, Any] | None = None
        ) -> dict[str, bool]:
            options = options or {}
            result = await session.navigateTree(
                target_id,
                {
                    "summarize": options.get("summarize"),
                    "customInstructions": options.get("customInstructions"),
                    "replaceInstructions": options.get("replaceInstructions"),
                    "label": options.get("label"),
                },
            )
            return {"cancelled": result["cancelled"]}

        async def switch_session(
            session_path: str, options: dict[str, Any] | None = None
        ) -> dict[str, bool]:
            return await runtime_host.switch_session(session_path, options)

        async def reload() -> None:
            await session.reload()

        def shutdown_handler() -> None:
            nonlocal shutdown_requested
            shutdown_requested = True

        def on_error(err: Any) -> None:
            output(
                _compact(
                    {
                        "type": "extension_error",
                        "extensionPath": err.get("extensionPath"),
                        "event": err.get("event"),
                        "error": err.get("error"),
                    }
                )
            )

        await session.bindExtensions(
            {
                "uiContext": create_extension_ui_context(),
                "mode": "rpc",
                "commandContextActions": {
                    "waitForIdle": wait_for_idle,
                    "newSession": new_session,
                    "fork": fork,
                    "navigateTree": navigate_tree,
                    "switchSession": switch_session,
                    "reload": reload,
                },
                "shutdownHandler": shutdown_handler,
                "onError": on_error,
            }
        )

        if unsubscribe is not None:
            unsubscribe()
        if unsubscribe_backpressure is not None:
            unsubscribe_backpressure()
        unsubscribe = session.subscribe(output)

        async def drain_backpressure(*_event: Any) -> None:
            # The source passes a zero-arg async listener; the port's agent calls
            # listeners with ``(event, signal)`` and awaits their result.
            await wait_for_raw_stdout_backpressure()

        unsubscribe_backpressure = session.agent.subscribe(drain_backpressure)

    async def set_rebind_session_callback(*_args: Any) -> None:
        await rebind_session()

    runtime_host.set_rebind_session(set_rebind_session_callback)

    def register_signal_handlers() -> None:
        signals: list[str] = ["SIGTERM"]
        if sys.platform != "win32":
            signals.append("SIGHUP")

        for signal_name in signals:
            signal_number = getattr(signal_module, signal_name)

            def handler(
                signum: int, frame: Any, _signal_name: str = signal_name
            ) -> None:
                kill_tracked_detached_children()
                exit_code = 129 if _signal_name == "SIGHUP" else 143
                loop.call_soon_threadsafe(
                    lambda: loop.create_task(shutdown(exit_code, _signal_name))
                )

            previous = signal_module.getsignal(signal_number)
            signal_module.signal(signal_number, handler)

            def restore_signal(
                _signal_number: int = signal_number,
                _previous: Any = previous,
            ) -> None:
                signal_module.signal(_signal_number, _previous)

            signal_cleanup_handlers.append(restore_signal)

    async def plugin_data() -> PluginList:
        return await list_plugin_resources(
            cast("DefaultResourceLoader", session.resourceLoader)
        )

    async def handle_command(command: RpcCommand) -> RpcResponse | None:
        command_type = command.get("type")
        id = command.get("id")

        # =================================================================
        # Prompting
        # =================================================================

        if command_type == "prompt":
            # Start prompt handling immediately, but emit the authoritative response only after
            # prompt preflight succeeds. Queued and immediately handled prompts also count as success.
            preflight_succeeded = False

            def preflight_result(did_succeed: bool) -> None:
                nonlocal preflight_succeeded
                if did_succeed:
                    preflight_succeeded = True
                    output(success(id, "prompt"))

            async def run_prompt() -> None:
                try:
                    await session.prompt(
                        cast("str", command.get("message")),
                        {
                            "images": command.get("images"),
                            "streamingBehavior": command.get("streamingBehavior"),
                            "source": "rpc",
                            "preflightResult": preflight_result,
                        },
                    )
                except Exception as e:  # noqa: BLE001 - 后台 prompt 失败经协议上报
                    if not preflight_succeeded:
                        output(error(id, "prompt", str(e)))

            asyncio.ensure_future(run_prompt())
            return None

        if command_type == "steer":
            await session.steer(
                cast("str", command.get("message")), command.get("images")
            )
            return success(id, "steer")

        if command_type == "follow_up":
            await session.followUp(
                cast("str", command.get("message")), command.get("images")
            )
            return success(id, "follow_up")

        if command_type == "abort":
            # 先清空排队消息，避免中止后为已取消的消息自动续跑。
            session.clearQueue()
            await session.abort()
            return success(id, "abort")

        if command_type == "new_session":
            parent_session = command.get("parentSession")
            options = {"parentSession": parent_session} if parent_session else None
            result = await runtime_host.new_session(options)
            if not result.get("cancelled"):
                await rebind_session()
            return success(id, "new_session", result)

        # =================================================================
        # State
        # =================================================================

        if command_type == "get_state":
            state = _compact(
                {
                    "model": session.model,
                    "thinkingLevel": session.thinking_level,
                    "isStreaming": session.isStreaming,
                    "isCompacting": session.isCompacting,
                    "steeringMode": session.steeringMode,
                    "followUpMode": session.followUpMode,
                    "sessionFile": session.sessionFile,
                    "sessionId": session.session_id,
                    "sessionName": session.session_name,
                    "autoCompactionEnabled": session.autoCompactionEnabled,
                    "messageCount": len(session.messages),
                    "pendingMessageCount": session.pendingMessageCount,
                }
            )
            return success(id, "get_state", state)

        # =================================================================
        # Desktop
        # =================================================================

        if command_type == "hello":
            return success(id, "hello", hello_data())

        if command_type == "list_sessions":
            infos = await list_sessions_from_dir(
                session.sessionManager.get_session_dir()
            )
            return success(id, "list_sessions", list_sessions_data(infos))

        if command_type == "get_session_messages":
            parent_file = session.sessionManager.get_session_file()
            if parent_file is None:
                return error(
                    id,
                    "get_session_messages",
                    "当前会话没有会话文件，无法读取后代会话",
                )
            session_path = command.get("sessionPath")
            if not isinstance(session_path, str) or not session_path:
                return error(
                    id,
                    "get_session_messages",
                    "sessionPath must be a non-empty string",
                )
            data, message = session_messages_data(
                session.sessionManager.get_session_dir(), parent_file, session_path
            )
            if data is None:
                return error(id, "get_session_messages", message)
            return success(id, "get_session_messages", data)

        if command_type == "get_auth_status":
            return success(
                id, "get_auth_status", auth_status_data(session.modelRegistry)
            )

        if command_type == "get_trust":
            store = ProjectTrustStore(runtime_host.services["agentDir"])
            return success(id, "get_trust", trust_data(store, runtime_host.cwd))

        if command_type == "set_trust":
            trusted = command.get("trusted")
            if not isinstance(trusted, bool):
                return error(id, "set_trust", "trusted must be a boolean")
            store = ProjectTrustStore(runtime_host.services["agentDir"])
            store.set(runtime_host.cwd, trusted)
            return success(id, "set_trust", trust_data(store, runtime_host.cwd))

        # =================================================================
        # Plugins
        # =================================================================

        if command_type == "list_plugins":
            return success(id, "list_plugins", await plugin_data())

        if command_type == "set_plugin_enabled":
            kind = command.get("kind")
            path = command.get("path")
            enabled = command.get("enabled")
            if (
                kind not in ("skill", "extension")
                or not isinstance(path, str)
                or not isinstance(enabled, bool)
            ):
                return error(id, "set_plugin_enabled", "kind、path、enabled 参数无效")
            if session.isStreaming:
                return error(id, "set_plugin_enabled", "生成中，暂时无法修改插件")
            await set_plugin_resource_enabled(
                cast("DefaultResourceLoader", session.resourceLoader),
                session.settingsManager,
                cast("ResourceKind", kind),
                path,
                enabled,
            )
            await session.reload()
            return success(id, "set_plugin_enabled", await plugin_data())

        if command_type == "delete_plugin":
            kind = command.get("kind")
            path = command.get("path")
            if kind not in ("skill", "extension") or not isinstance(path, str):
                return error(id, "delete_plugin", "kind、path 参数无效")
            if session.isStreaming:
                return error(id, "delete_plugin", "生成中，暂时无法修改插件")
            await delete_plugin_resource(
                cast("DefaultResourceLoader", session.resourceLoader),
                session.settingsManager,
                cast("ResourceKind", kind),
                path,
            )
            await session.reload()
            return success(id, "delete_plugin", await plugin_data())

        if command_type == "add_skill":
            scope = command.get("scope")
            source_path = command.get("sourcePath")
            if scope not in ("global", "project") or not isinstance(source_path, str):
                return error(id, "add_skill", "scope、sourcePath 参数无效")
            if session.isStreaming:
                return error(id, "add_skill", "生成中，暂时无法修改插件")
            await add_skill_resource(
                cast("DefaultResourceLoader", session.resourceLoader),
                cast("ResourceScope", scope),
                source_path,
            )
            await session.reload()
            return success(id, "add_skill", await plugin_data())

        # =================================================================
        # Model
        # =================================================================

        if command_type == "set_model":
            models = await session.modelRegistry.get_available()
            provider = command.get("provider")
            model_id = command.get("modelId")
            model = next(
                (
                    m
                    for m in models
                    if m["provider"] == provider and m["id"] == model_id
                ),
                None,
            )
            if model is None:
                return error(id, "set_model", f"Model not found: {provider}/{model_id}")
            await session.setModel(cast("Any", model))
            return success(id, "set_model", model)

        if command_type == "cycle_model":
            result = await session.cycleModel()
            if result is None:
                return success(id, "cycle_model", None)
            return success(id, "cycle_model", result)

        if command_type == "get_available_models":
            models = await session.modelRegistry.get_available()
            return success(id, "get_available_models", {"models": models})

        if command_type == "get_model_catalog":
            return success(
                id, "get_model_catalog", model_catalog_data(session.modelRegistry)
            )

        if command_type == "save_custom_model":
            try:
                save_custom_model(
                    session.modelRegistry,
                    command.get("provider"),
                    command.get("model"),
                )
            except CustomModelsError as exc:
                return error(id, "save_custom_model", str(exc))
            return success(
                id,
                "save_custom_model",
                model_catalog_update_data(session.modelRegistry),
            )

        if command_type == "delete_custom_provider":
            provider = command.get("provider")
            if (
                isinstance(provider, str)
                and session.model is not None
                and session.model.get("provider") == provider
            ):
                return error(
                    id,
                    "delete_custom_provider",
                    "当前会话正在使用该供应商，请先切换模型",
                )
            try:
                delete_custom_provider(session.modelRegistry, provider)
            except CustomModelsError as exc:
                return error(id, "delete_custom_provider", str(exc))
            return success(
                id,
                "delete_custom_provider",
                model_catalog_update_data(session.modelRegistry),
            )

        if command_type == "test_model":
            data, message = await test_model_data(
                session, command.get("provider"), command.get("modelId")
            )
            if data is None:
                return error(id, "test_model", message or "Invalid test_model request")
            return success(id, "test_model", data)

        # =================================================================
        # Thinking
        # =================================================================

        if command_type == "set_thinking_level":
            session.setThinkingLevel(cast("Any", command.get("level")))
            return success(id, "set_thinking_level")

        if command_type == "cycle_thinking_level":
            level = session.cycleThinkingLevel()
            if level is None:
                return success(id, "cycle_thinking_level", None)
            return success(id, "cycle_thinking_level", {"level": level})

        # =================================================================
        # Queue Modes
        # =================================================================

        if command_type == "set_steering_mode":
            session.setSteeringMode(cast("Any", command.get("mode")))
            return success(id, "set_steering_mode")

        if command_type == "set_follow_up_mode":
            session.setFollowUpMode(cast("Any", command.get("mode")))
            return success(id, "set_follow_up_mode")

        # =================================================================
        # Compaction
        # =================================================================

        if command_type == "compact":
            result = await session.compact(command.get("customInstructions"))
            return success(id, "compact", result)

        if command_type == "set_auto_compaction":
            session.setAutoCompactionEnabled(cast("bool", command.get("enabled")))
            return success(id, "set_auto_compaction")

        # =================================================================
        # Retry
        # =================================================================

        if command_type == "set_auto_retry":
            session.setAutoRetryEnabled(cast("bool", command.get("enabled")))
            return success(id, "set_auto_retry")

        if command_type == "abort_retry":
            session.abortRetry()
            return success(id, "abort_retry")

        # =================================================================
        # Bash
        # =================================================================

        if command_type == "bash":
            result = await session.executeBash(
                cast("str", command.get("command")),
                None,
                {"excludeFromContext": command.get("excludeFromContext")},
            )
            return success(id, "bash", result)

        if command_type == "abort_bash":
            session.abortBash()
            return success(id, "abort_bash")

        # =================================================================
        # Session
        # =================================================================

        if command_type == "get_session_stats":
            stats = session.getSessionStats()
            return success(id, "get_session_stats", stats)

        if command_type == "export_html":
            path = await session.exportToHtml(command.get("outputPath"))
            return success(id, "export_html", {"path": path})

        if command_type == "switch_session":
            # RPC 线路参数在协议中约定为字符串，JSON 解析后类型被放宽。
            result = await runtime_host.switch_session(
                cast(str, command.get("sessionPath"))
            )
            if not result.get("cancelled"):
                await rebind_session()
            return success(id, "switch_session", result)

        if command_type == "fork":
            # RPC 线路参数在协议中约定为字符串，JSON 解析后类型被放宽。
            result = await runtime_host.fork(cast(str, command.get("entryId")))
            if not result.get("cancelled"):
                await rebind_session()
            return success(
                id,
                "fork",
                _compact(
                    {
                        "text": result.get("selectedText"),
                        "cancelled": result.get("cancelled"),
                    }
                ),
            )

        if command_type == "clone":
            leaf_id = session.sessionManager.get_leaf_id()
            if not leaf_id:
                return error(
                    id, "clone", "Cannot clone session: no current entry selected"
                )
            result = await runtime_host.fork(leaf_id, {"position": "at"})
            if not result.get("cancelled"):
                await rebind_session()
            return success(id, "clone", {"cancelled": result.get("cancelled")})

        if command_type == "get_fork_messages":
            messages = session.getUserMessagesForForking()
            return success(id, "get_fork_messages", {"messages": messages})

        if command_type == "get_last_assistant_text":
            text = session.getLastAssistantText()
            return success(id, "get_last_assistant_text", _compact({"text": text}))

        if command_type == "set_session_name":
            name = (command.get("name") or "").strip()
            if not name:
                return error(id, "set_session_name", "Session name cannot be empty")
            session.setSessionName(name)
            return success(id, "set_session_name")

        # =================================================================
        # Messages
        # =================================================================

        if command_type == "get_messages":
            return success(id, "get_messages", {"messages": session.messages})

        # =================================================================
        # Commands (available for invocation via prompt)
        # =================================================================

        if command_type == "get_commands":
            commands: list[RpcSlashCommand] = []

            for registered_command in session.extensionRunner.get_registered_commands():
                commands.append(
                    cast(
                        "RpcSlashCommand",
                        _compact(
                            {
                                "name": registered_command.get("invocationName"),
                                "description": registered_command.get("description"),
                                "source": "extension",
                                "sourceInfo": registered_command.get("sourceInfo"),
                            }
                        ),
                    )
                )

            for template in session.promptTemplates:
                commands.append(
                    cast(
                        "RpcSlashCommand",
                        _compact(
                            {
                                "name": template.get("name"),
                                "description": template.get("description"),
                                "source": "prompt",
                                "sourceInfo": template.get("sourceInfo"),
                            }
                        ),
                    )
                )

            for skill in session.resourceLoader.get_skills()["skills"]:
                commands.append(
                    cast(
                        "RpcSlashCommand",
                        _compact(
                            {
                                "name": f"skill:{skill.get('name')}",
                                "description": skill.get("description"),
                                "source": "skill",
                                "sourceInfo": skill.get("sourceInfo"),
                            }
                        ),
                    )
                )

            return success(id, "get_commands", {"commands": commands})

        unknown_command_type = command_type if command_type is not None else ""
        return error(
            id, unknown_command_type, f"Unknown command: {unknown_command_type}"
        )

    def noop_detach() -> None:
        return None

    detach_input: Callable[[], None] = noop_detach
    input_active = True

    async def shutdown(exit_code: int = 0, signal_name: str | None = None) -> None:
        nonlocal shutting_down
        if shutting_down:
            sys.exit(exit_code)
        shutting_down = True
        for cleanup in signal_cleanup_handlers:
            cleanup()
        if unsubscribe is not None:
            unsubscribe()
        if unsubscribe_backpressure is not None:
            unsubscribe_backpressure()
        await runtime_host.dispose()
        detach_input()
        # process.stdin.pause() has no Python equivalent.
        if signal_name != "SIGTERM":
            await flush_raw_stdout()
        sys.exit(exit_code)

    async def check_shutdown_requested() -> None:
        if not shutdown_requested:
            return
        await shutdown()

    async def handle_input_line(line: str) -> None:
        try:
            parsed = json.loads(line)
        except ValueError as parseError:
            output(error(None, "parse", f"Failed to parse command: {parseError}"))
            await wait_for_raw_stdout_backpressure()
            return

        # Handle extension UI responses
        if isinstance(parsed, dict) and parsed.get("type") == "extension_ui_response":
            response = parsed
            # RPC 线路字段中的 id 由协议约定为字符串。
            pending_id = cast(str, response.get("id"))
            pending = pending_extension_requests.get(pending_id)
            if pending is not None:
                pending_extension_requests.pop(pending_id, None)
                pending[0](response)
            return

        command: RpcCommand = parsed if isinstance(parsed, dict) else {}
        try:
            response = await handle_command(command)
            if response is not None:
                output(response)
                await wait_for_raw_stdout_backpressure()
            await check_shutdown_requested()
        except SystemExit:
            raise
        except Exception as commandError:  # noqa: BLE001 - 命令失败经协议上报
            output(error(command.get("id"), command.get("type"), str(commandError)))
            await wait_for_raw_stdout_backpressure()

    def on_input_end() -> None:
        if not input_active:
            return
        loop.call_soon_threadsafe(lambda: loop.create_task(shutdown()))

    def attach_input() -> Callable[[], None]:
        def schedule_line(line: str) -> None:
            if not input_active:
                return
            asyncio.run_coroutine_threadsafe(handle_input_line(line), loop)

        detach_jsonl = attach_jsonl_line_reader(
            _StdinLineSource(sys.stdin, on_input_end), schedule_line
        )

        def detach() -> None:
            nonlocal input_active
            input_active = False
            detach_jsonl()

        return detach

    await rebind_session()
    register_signal_handlers()

    detach_input = attach_input()

    # Keep process alive forever (``return new Promise(() => {})`` in the source)
    await asyncio.Event().wait()

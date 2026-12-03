"""The programmatic SDK entry point.

Re-exports the runtime/services module surface plus the tool factories, then
provides :func:`create_agent_session`.

Deviation: when no model can be resolved, ``create_agent_session`` still passes
``model=None`` into ``Agent``; the port's ``agent`` package substitutes its own
``DEFAULT_MODEL`` placeholder for a missing initial model (the TS ``Agent`` keeps
``undefined``). The SDK behavior itself is unchanged: ``thinkingLevel`` becomes
``"off"``, no ``model_change`` entry is written, and ``modelFallbackMessage``
reports the same text as upstream.
"""

import os
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast

from agent.agent import Agent
from agent.harness.session import SessionManager
from agent.types import AgentMessage
from ai.env_api_keys import AMBIENT_AUTH_MARKER, get_env_api_key
from ai.model.models_thinking import clamp_thinking_level
from ai.providers.model_schema import ModelThinkingLevel
from ai.types import Model

from ..config import DEFAULT_THINKING_LEVEL, get_agent_dir
from ..utils.paths import resolve_path
from .agent_session import AgentSession
from .agent_session_runtime import *  # noqa: F403 - 重新导出运行时 API
from .auth_guidance import format_no_models_available_message
from .auth_storage import AuthStorage
from .messages import convert_to_llm
from .model_registry import ModelRegistry
from .model_resolver import find_initial_model
from .provider_attribution import merge_provider_attribution_headers
from .resource_loader import DefaultResourceLoader, ResourceLoader
from .session_paths import get_default_session_dir
from .settings_manager import SettingsManager
from .tools import (
    ToolName,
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
        agent.state.messages = existing_session["messages"]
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

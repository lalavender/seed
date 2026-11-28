"""Cwd-bound runtime services.

Deviation: ``createAgentSessionFromServices`` imports :mod:`coding_agent.core.sdk`
lazily inside the function. The module graph is cyclic
(``sdk -> agent-session-runtime -> agent-session-services -> sdk``); resolving the
``create_agent_session`` import at call time keeps the cycle harmless while
preserving the same runtime behavior.
"""

import os
from typing import TYPE_CHECKING, Any, Literal, Required, TypedDict, cast

from agent.harness.session import SessionManager

from ..config import get_agent_dir
from ..utils.paths import resolve_path
from .auth_storage import AuthStorage
from .model_registry import ModelRegistry, ProviderConfigInput
from .resource_loader import (
    DefaultResourceLoader,
    DefaultResourceLoaderOptions,
    ResourceLoader,
    ResourceLoaderReloadOptions,
)
from .settings_manager import SettingsManager

if TYPE_CHECKING:
    from agent.types import ThinkingLevel
    from ai.types import Model

    from .extensions import SessionStartEvent, ToolDefinition

    # ``Omit<CreateAgentSessionOptions, ...>`` slices used by the TS signature.
    CreateAgentSessionOptions = dict[str, Any]
    CreateAgentSessionResult = dict[str, Any]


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
    agent_dir: Required[str]
    auth_storage: AuthStorage
    settings_manager: SettingsManager
    model_registry: ModelRegistry
    extension_flag_values: dict[str, bool | str]
    resource_loader_options: ResourceLoaderOptionsInput
    resourceLoaderReloadOptions: ResourceLoaderReloadOptions


class CreateAgentSessionFromServicesOptions(TypedDict, total=False):
    """Inputs for creating an AgentSession from already-created services.

    Use this after services exist and any cwd-bound model/tool/session options
    have been resolved against those services.
    """

    services: AgentSessionServices
    sessionManager: SessionManager
    sessionStartEvent: SessionStartEvent
    model: Model
    thinkingLevel: ThinkingLevel
    scopedModels: list[
        dict[str, Any]
    ]  # {"model": Model, "thinkingLevel": ThinkingLevel}
    tools: list[str]
    excludeTools: bool
    noTools: bool
    customTools: list[ToolDefinition]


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
            extensions_result["runtime"].flagValues[name] = True
            continue
        if isinstance(value, str):
            extensions_result["runtime"].flagValues[name] = value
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
    resource_loader = DefaultResourceLoader(resource_loader_options)  # type: ignore[reportArgumentType]
    await resource_loader.reload(options.get("resourceLoaderReloadOptions"))

    diagnostics: list[AgentSessionRuntimeDiagnostic] = []
    extensions_result = resource_loader.get_extensions()
    for registration in extensions_result["runtime"].pendingProviderRegistrations:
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
    extensions_result["runtime"].pendingProviderRegistrations = []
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
    from . import sdk

    services = options["services"]
    return await sdk.create_agent_session(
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

"""桌面端 RPC 的命令表与响应数据构造。"""

import importlib.metadata
from typing import Protocol

from agent.harness.session import SessionInfo
from ai.providers.all import get_builtin_providers

from ...config import VERSION
from ...core.auth_storage import AuthStatus
from ...core.trust_manager import ProjectTrustStore
from .rpc_types import (
    RpcAuthProvider,
    RpcAuthStatusData,
    RpcHelloData,
    RpcListSessionsData,
    RpcSessionEntry,
    RpcTrustData,
)

RPC_PROTOCOL_VERSION = 1

#: 由 ``handle_command`` 处理、并出现在 ``hello.commands`` 的命令。
#: 新增命令时两处一起改；``extension_ui_response`` 走独立通道，不在此列。
RPC_COMMANDS: tuple[str, ...] = (
    "prompt",
    "steer",
    "follow_up",
    "abort",
    "new_session",
    "get_state",
    "set_model",
    "cycle_model",
    "get_available_models",
    "set_thinking_level",
    "cycle_thinking_level",
    "set_steering_mode",
    "set_follow_up_mode",
    "compact",
    "set_auto_compaction",
    "set_auto_retry",
    "abort_retry",
    "bash",
    "abort_bash",
    "get_session_stats",
    "export_html",
    "switch_session",
    "fork",
    "clone",
    "get_fork_messages",
    "get_last_assistant_text",
    "set_session_name",
    "get_messages",
    "get_commands",
    "hello",
    "list_sessions",
    "get_auth_status",
    "get_trust",
    "set_trust",
    "list_plugins",
    "set_plugin_enabled",
    "delete_plugin",
    "add_skill",
)


class ProviderAuthSource(Protocol):
    """``get_auth_status`` 需要的 provider 认证查询接口。"""

    def get_provider_auth_status(self, provider: str) -> AuthStatus: ...

    def get_provider_display_name(self, provider: str) -> str: ...


def package_version() -> str:
    """返回已安装 seed 包的版本；源码未安装时读取项目清单。"""
    try:
        return importlib.metadata.version("seed")
    except importlib.metadata.PackageNotFoundError:
        return VERSION


def hello_data() -> RpcHelloData:
    return {
        "protocolVersion": RPC_PROTOCOL_VERSION,
        "version": package_version(),
        "commands": list(RPC_COMMANDS),
    }


def session_entry(info: SessionInfo) -> RpcSessionEntry:
    """把会话元数据投影为契约字段；不暴露 allMessagesText。"""
    entry: RpcSessionEntry = {
        "path": info["path"],
        "id": info["id"],
        "cwd": info["cwd"],
        "created": info["created"].isoformat(),
        "modified": info["modified"].isoformat(),
        "messageCount": info["messageCount"],
    }
    name = info.get("name")
    if name:
        entry["name"] = name
    parent = info.get("parentSessionPath")
    if parent:
        entry["parentSessionPath"] = parent
    first_message = info.get("firstMessage")
    if first_message:
        entry["firstMessage"] = first_message
    return entry


def list_sessions_data(infos: list[SessionInfo]) -> RpcListSessionsData:
    ordered = sorted(infos, key=lambda info: info["modified"], reverse=True)
    return {"sessions": [session_entry(info) for info in ordered]}


def auth_status_data(source: ProviderAuthSource) -> RpcAuthStatusData:
    providers: list[RpcAuthProvider] = []
    for provider in get_builtin_providers():
        status = source.get_provider_auth_status(provider)
        entry: RpcAuthProvider = {
            "id": provider,
            "name": source.get_provider_display_name(provider),
            "configured": bool(status.get("configured")),
        }
        auth_source = status.get("source")
        if auth_source:
            entry["source"] = auth_source
        label = status.get("label")
        if label:
            entry["label"] = label
        providers.append(entry)
    providers.sort(
        key=lambda entry: (not entry["configured"], entry["name"].casefold())
    )
    return {"providers": providers}


def trust_data(store: ProjectTrustStore, cwd: str) -> RpcTrustData:
    return {"path": cwd, "trusted": store.get(cwd)}

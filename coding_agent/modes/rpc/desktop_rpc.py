"""桌面端 RPC 的命令表与响应数据构造。"""

import importlib.metadata
import os
from typing import Protocol

from agent.harness.session import (
    SessionInfo,
    SessionManager,
    read_session_header,
)
from ai.providers.all import get_builtin_providers

from ...app_config import VERSION
from ...core.model_access import AuthStatus
from ...core.settings import ProjectTrustStore
from .rpc_types import (
    RpcAuthProvider,
    RpcAuthStatusData,
    RpcHelloData,
    RpcListSessionsData,
    RpcSessionEntry,
    RpcSessionMessagesData,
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
    "get_session_messages",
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
        "status": info["status"],
    }
    name = info.get("name")
    if name:
        entry["name"] = name
    parent = info.get("parentSessionPath")
    if parent:
        entry["parentSessionPath"] = parent
    parent_kind = info.get("parentSessionKind")
    if parent_kind:
        entry["parentSessionKind"] = parent_kind
    first_message = info.get("firstMessage")
    if first_message:
        entry["firstMessage"] = first_message
    model = info.get("model")
    if model is not None:
        entry["model"] = model
    return entry


def list_sessions_data(infos: list[SessionInfo]) -> RpcListSessionsData:
    ordered = sorted(infos, key=lambda info: info["modified"], reverse=True)
    return {"sessions": [session_entry(info) for info in ordered]}


MAX_PARENT_DEPTH = 32


def _reaches_ancestor(start: str, ancestor: str) -> bool:
    """沿 ``parentSession`` 从 ``start`` 向上走，判断能否到达 ``ancestor``。

    深度上限与 visited 集合同时防住损坏的父指针（自指或环）。
    """
    target = os.path.realpath(ancestor)
    visited: set[str] = set()
    current = os.path.realpath(start)
    for _ in range(MAX_PARENT_DEPTH):
        if current == target:
            return True
        if current in visited:
            return False
        visited.add(current)
        header = read_session_header(current)
        parent = header.get("parentSession") if header is not None else None
        if not isinstance(parent, str) or not parent:
            return False
        current = os.path.realpath(parent)
    return False


def session_messages_data(
    session_dir: str, parent_file: str, session_path: str
) -> tuple[RpcSessionMessagesData | None, str]:
    """读取一个后代会话的消息；越界、缺失或非后代时返回错误文本。

    fork 与内部子会话都算后代。先校验路径与文件再 ``SessionManager.open``，
    避免对缺失路径顺手创建空会话。
    """
    child_path = os.path.realpath(session_path)
    if os.path.dirname(child_path) != os.path.realpath(session_dir):
        return None, "sessionPath 不在父会话的 session 目录中"
    if not os.path.isfile(child_path):
        return None, "sessionPath 指向的会话文件不存在"
    # 必须是严格后代：请求父会话自己用 get_messages。
    if child_path == os.path.realpath(parent_file) or not _reaches_ancestor(
        child_path, parent_file
    ):
        return None, "sessionPath 不是当前会话的后代会话"
    child = SessionManager.open(child_path)
    context = child.build_session_context()
    return {
        "messages": context["messages"],
        "name": child.get_session_name() or "",
    }, ""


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

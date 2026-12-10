"""桌面端 RPC 的命令表与响应数据构造。"""

import importlib.metadata
import os
import time
from typing import Any, Protocol

from agent.harness.session import (
    SessionInfo,
    SessionManager,
    read_session_header,
)
from ai.providers.all import get_builtin_providers

from ...app_config import VERSION
from ...core.custom_models import load_models_config
from ...core.model_access import AuthStatus, ModelRegistry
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
    "get_model_catalog",
    "save_custom_model",
    "delete_custom_provider",
    "test_model",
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


def _catalog_token_count(value: Any, default: int) -> int:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return int(value)
    return default


def _custom_model_entry(model: Any) -> dict[str, Any] | None:
    if not isinstance(model, dict):
        return None
    model_id = model.get("id")
    if not isinstance(model_id, str) or not model_id:
        return None
    context_window = model.get("contextWindow")
    max_tokens = model.get("maxTokens")
    return {
        "id": model_id,
        "name": model.get("name") or model_id,
        "contextWindow": int(context_window)
        if isinstance(context_window, (int, float))
        else 128000,
        "maxTokens": int(max_tokens) if isinstance(max_tokens, (int, float)) else 16384,
        "reasoning": bool(model.get("reasoning")),
    }


def model_catalog_data(registry: ModelRegistry) -> dict[str, Any]:
    """构造 ``get_model_catalog`` 的响应数据；不泄露任何凭据或请求头。"""
    built_in_ids = set(get_builtin_providers())
    models: list[dict[str, Any]] = []
    for model in registry.get_all():
        if model.get("type") not in (None, "chat"):
            continue
        provider_id = model.get("provider")
        model_id = model.get("id")
        if not isinstance(provider_id, str) or not provider_id:
            continue
        if not isinstance(model_id, str) or not model_id:
            continue
        models.append(
            {
                "provider": provider_id,
                "providerName": registry.get_provider_display_name(provider_id),
                "id": model_id,
                "name": model.get("name") or model_id,
                "api": model.get("api") or "",
                "builtIn": provider_id in built_in_ids,
                "configured": registry.has_configured_auth(model),
                "reasoning": bool(model.get("reasoning")),
                "input": list(model.get("input") or ["text"]),
                "contextWindow": _catalog_token_count(model.get("contextWindow"), 0),
                "maxTokens": _catalog_token_count(model.get("maxTokens"), 0),
            }
        )

    config, config_error = load_models_config(registry)
    error = registry.get_error() or config_error
    provider_configs: dict[str, Any] = {}
    if config is not None and error is None:
        raw_providers = config.get("providers")
        if isinstance(raw_providers, dict):
            provider_configs = raw_providers

    def catalog_provider_name(provider_id: str) -> str:
        if provider_id not in built_in_ids:
            provider_config = provider_configs.get(provider_id)
            if isinstance(provider_config, dict):
                config_name = provider_config.get("name")
                if isinstance(config_name, str) and config_name.strip():
                    return config_name
        return registry.get_provider_display_name(provider_id)

    for entry in models:
        entry["providerName"] = catalog_provider_name(entry["provider"])

    custom: list[dict[str, Any]] = []
    if error is None:
        for provider_id, provider_config in provider_configs.items():
            if provider_id in built_in_ids or not isinstance(provider_config, dict):
                continue
            model_defs = provider_config.get("models")
            model_defs = model_defs if isinstance(model_defs, list) else []
            custom_models = [
                entry
                for entry in (_custom_model_entry(item) for item in model_defs)
                if entry is not None
            ]
            base_url = provider_config.get("baseUrl")
            api = provider_config.get("api")
            first_model = model_defs[0] if model_defs else {}
            if not isinstance(first_model, dict):
                first_model = {}
            api_key = provider_config.get("apiKey")
            custom.append(
                {
                    "id": provider_id,
                    "name": catalog_provider_name(provider_id),
                    "baseUrl": base_url
                    if isinstance(base_url, str)
                    else first_model.get("baseUrl") or "",
                    "api": api
                    if isinstance(api, str)
                    else first_model.get("api") or "",
                    "builtIn": False,
                    "hasApiKey": isinstance(api_key, str) and bool(api_key.strip()),
                    "models": custom_models,
                }
            )
        custom.sort(key=lambda entry: entry["name"].casefold())

    provider_ids = set(built_in_ids)
    provider_ids.update(model["provider"] for model in models)
    provider_ids.update(provider_configs)
    providers: list[dict[str, Any]] = []
    for provider_id in provider_ids:
        status = registry.get_provider_auth_status(provider_id)
        entry: dict[str, Any] = {
            "id": provider_id,
            "name": catalog_provider_name(provider_id),
            "builtIn": provider_id in built_in_ids,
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
        key=lambda entry: (
            not entry["configured"],
            entry["name"].casefold(),
            entry["id"],
        )
    )

    data: dict[str, Any] = {
        "models": models,
        "providers": providers,
        "custom": custom,
    }
    if error:
        data["error"] = error
    return data


def model_catalog_update_data(registry: ModelRegistry) -> dict[str, Any]:
    """保存/删除后的目录响应。"""
    return {"catalog": model_catalog_data(registry)}


async def test_model_data(
    session: Any, provider: Any, model_id: Any
) -> tuple[dict[str, Any] | None, str | None]:
    """执行一次模型连接测试；参数错误返回错误文本，模型失败返回 ok=false。"""
    if (
        not isinstance(provider, str)
        or not provider
        or not isinstance(model_id, str)
        or not model_id
    ):
        return None, "provider and modelId must be non-empty strings"

    started = time.monotonic()
    model = session.modelRegistry.find(provider, model_id)
    if model is None:
        return {
            "ok": False,
            "error": f"Model not found: {provider}/{model_id}",
            "latencyMs": 0,
        }, None

    result = await session.test_model_connection(model)
    data = dict(result)
    data["latencyMs"] = int((time.monotonic() - started) * 1000)
    return data, None


def trust_data(store: ProjectTrustStore, cwd: str) -> RpcTrustData:
    return {"path": cwd, "trusted": store.get(cwd)}

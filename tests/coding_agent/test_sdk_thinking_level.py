"""``create_agent_session`` 的思考等级解析：三条来源都不能被无条件覆盖。

回归 #31：``sdk.py`` 曾把 ``thinking_level`` 无条件重置为 ``"off"``，
让 options、会话恢复、设置默认值三条来源全部失效。
"""

import asyncio
from pathlib import Path
from typing import Any

from agent.harness.session import SessionManager
from coding_agent.core.auth_storage import AuthStorage
from coding_agent.core.model_registry import ModelRegistry
from coding_agent.core.sdk import create_agent_session
from coding_agent.core.settings_manager import SettingsManager


def _reasoning_model(**overrides: Any) -> dict[str, Any]:
    """支持 minimal..xhigh、不支持 off 的推理模型（对标 anthropic/claude-fable-5）。"""
    model: dict[str, Any] = {
        "id": "claude-fable-5",
        "name": "Claude Fable 5",
        "api": "anthropic-messages",
        "provider": "anthropic",
        "baseUrl": "",
        "reasoning": True,
        "input": ["text"],
        "contextWindow": 200000,
        "maxTokens": 8192,
        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
        "thinkingLevelMap": {
            level: level for level in ("minimal", "low", "medium", "high", "xhigh")
        },
    }
    model.update(overrides)
    return model


async def _create(
    tmp: Path,
    *,
    model: dict[str, Any] | None = None,
    thinking_level: str | None = None,
    session_manager: SessionManager | None = None,
    settings_manager: SettingsManager | None = None,
) -> Any:
    options: dict[str, Any] = {
        "cwd": str(tmp),
        "agentDir": str(tmp / "agent"),
        "authStorage": AuthStorage.in_memory(),
        "modelRegistry": ModelRegistry.in_memory(AuthStorage.in_memory()),
        "settingsManager": settings_manager or SettingsManager.in_memory(),
        "sessionManager": session_manager or SessionManager.in_memory(str(tmp)),
        "tools": [],
    }
    if model is not None:
        options["model"] = model
    if thinking_level is not None:
        options["thinkingLevel"] = thinking_level
    result = await create_agent_session(options)
    return result["session"]


def test_explicit_thinking_level_survives_clamping(tmp_path: Path) -> None:
    """options.thinkingLevel 在模型支持该等级时必须原样保留。"""
    session = asyncio.run(
        _create(tmp_path, model=_reasoning_model(), thinking_level="high")
    )
    try:
        assert session.thinking_level == "high"
    finally:
        session.dispose()


def test_without_model_thinking_level_is_off(tmp_path: Path) -> None:
    """没有解析到模型时思考等级固定为 off。"""
    session = asyncio.run(_create(tmp_path, thinking_level="high"))
    try:
        assert session.thinking_level == "off"
    finally:
        session.dispose()


def test_session_restore_thinking_level_wins(tmp_path: Path) -> None:
    """已有会话记录里的 thinkingLevel 在恢复时必须生效。"""
    session_manager = SessionManager.in_memory(str(tmp_path / "restore"))
    session_manager.append_message(
        {
            "role": "user",
            "content": [{"type": "text", "text": "hi"}],
            "timestamp": 1,
        }
    )
    session_manager.append_thinking_level_change("medium")
    existing = session_manager.build_session_context()
    assert existing["thinkingLevel"] == "medium"
    assert existing["messages"], "需要有历史消息才会走进会话恢复分支"

    session = asyncio.run(
        _create(
            tmp_path / "restore",
            model=_reasoning_model(),
            session_manager=session_manager,
        )
    )
    try:
        assert session.thinking_level == "medium"
    finally:
        session.dispose()


def test_settings_default_thinking_level_is_used(tmp_path: Path) -> None:
    """options 不传时，设置里的默认思考等级同样不能被丢弃。"""
    settings_manager = SettingsManager.in_memory()
    settings_manager.set_default_thinking_level("high")
    session = asyncio.run(
        _create(tmp_path, model=_reasoning_model(), settings_manager=settings_manager)
    )
    try:
        assert session.thinking_level == "high"
    finally:
        session.dispose()

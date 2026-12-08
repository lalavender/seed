"""恢复会话时还原工具集合。"""

import asyncio

from agent.harness.session import SessionManager
from coding_agent.core.model_access import ModelRegistry
from coding_agent.core.session import AuthStorage, create_agent_session
from coding_agent.core.settings import SettingsManager


def test_bind_extensions_restores_saved_tools(tmp_path) -> None:
    async def run():
        auth = AuthStorage.in_memory()
        manager = SessionManager.in_memory()
        manager.append_tools_change(["read"])
        result = await create_agent_session(
            {
                "cwd": str(tmp_path),
                "agentDir": str(tmp_path / "agent"),
                "authStorage": auth,
                "modelRegistry": ModelRegistry.in_memory(auth),
                "settingsManager": SettingsManager.in_memory(),
                "sessionManager": manager,
                "tools": ["read", "bash"],
            }
        )
        session = result["session"]
        await session.bindExtensions({})
        active = session.getActiveToolNames()
        session.dispose()
        return active

    assert asyncio.run(run()) == ["read"]


def test_tool_changes_are_recorded_after_bind(tmp_path) -> None:
    async def run():
        auth = AuthStorage.in_memory()
        manager = SessionManager.in_memory()
        result = await create_agent_session(
            {
                "cwd": str(tmp_path),
                "agentDir": str(tmp_path / "agent"),
                "authStorage": auth,
                "modelRegistry": ModelRegistry.in_memory(auth),
                "settingsManager": SettingsManager.in_memory(),
                "sessionManager": manager,
                "tools": ["read", "bash"],
            }
        )
        session = result["session"]
        await session.bindExtensions({})
        session.setActiveToolsByName(["bash"])
        state = manager.get_active_tools_state()
        session.dispose()
        return state

    assert asyncio.run(run()) == ["bash"]

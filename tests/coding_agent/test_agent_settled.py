"""运行完全结束后发出 agent_settled。"""

import asyncio

from agent.harness.session import SessionManager
from coding_agent.core.model_access import ModelRegistry
from coding_agent.core.session import AuthStorage, create_agent_session
from coding_agent.core.settings import SettingsManager


def test_run_emits_agent_settled(tmp_path) -> None:
    async def run():
        auth = AuthStorage.in_memory()
        result = await create_agent_session(
            {
                "cwd": str(tmp_path),
                "agentDir": str(tmp_path / "agent"),
                "authStorage": auth,
                "modelRegistry": ModelRegistry.in_memory(auth),
                "settingsManager": SettingsManager.in_memory(),
                "sessionManager": SessionManager.in_memory(),
                "tools": ["read"],
            }
        )
        session = result["session"]
        events: list[dict] = []
        session.subscribe(events.append)

        async def noop(*_args, **_kwargs) -> None:
            return None

        session.agent.prompt = noop  # type: ignore[method-assign]
        session.agent.continue_ = noop  # type: ignore[method-assign]
        await session._run_agent_prompt([])
        session.dispose()
        return events

    events = asyncio.run(run())

    settled = [event for event in events if event.get("type") == "agent_settled"]
    assert settled == [{"type": "agent_settled", "aborted": False}]

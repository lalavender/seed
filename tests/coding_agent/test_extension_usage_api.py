"""扩展 ``appendUsage`` 写入会话用量条目的端到端检查。"""

import asyncio
from pathlib import Path

from agent.harness.session import SessionManager
from coding_agent.core.model_access import ModelRegistry
from coding_agent.core.resources import DefaultResourceLoader
from coding_agent.core.session import AuthStorage, create_agent_session
from coding_agent.core.settings import SettingsManager

EXTENSION_SOURCE = """
def extension(api):
    def on_session_start(event, ctx):
        api.appendUsage(
            {
                "kind": "subagent",
                "provider": "faux",
                "model": "faux-1",
                "usage": {"input": 4, "output": 2, "totalTokens": 6},
                "note": "explorer",
            }
        )

    api.on("session_start", on_session_start)
"""


def test_extension_append_usage_writes_entry(tmp_path: Path) -> None:
    extension = tmp_path / "usage_extension.py"
    extension.write_text(EXTENSION_SOURCE, encoding="utf-8")

    async def build():
        settings = SettingsManager.in_memory()
        loader = DefaultResourceLoader(
            {
                "cwd": str(tmp_path),
                "agentDir": str(tmp_path / "agent"),
                "settingsManager": settings,
                "noExtensions": True,
                "additionalExtensionPaths": [str(extension)],
                "noSkills": True,
                "noPromptTemplates": True,
                "noThemes": True,
                "noContextFiles": True,
            }
        )
        await loader.reload()
        assert loader.get_extensions()["errors"] == []
        auth = AuthStorage.in_memory()
        registry = ModelRegistry.in_memory(auth)
        session_manager = SessionManager.in_memory()
        result = await create_agent_session(
            {
                "cwd": str(tmp_path),
                "agentDir": str(tmp_path / "agent"),
                "authStorage": auth,
                "modelRegistry": registry,
                "settingsManager": settings,
                "resourceLoader": loader,
                "sessionManager": session_manager,
                "tools": ["read"],
            }
        )
        await result["session"].bindExtensions({})
        return result

    result = asyncio.run(build())
    session = result["session"]
    entries = [
        entry
        for entry in session.sessionManager.get_entries()
        if entry.get("type") == "usage"
    ]

    assert len(entries) == 1
    assert entries[0]["kind"] == "subagent"
    assert entries[0]["note"] == "explorer"
    assert entries[0]["usage"]["totalTokens"] == 6
    session.dispose()

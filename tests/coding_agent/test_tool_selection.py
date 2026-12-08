"""默认工具与 +/- 条目的解析。"""

import asyncio

import pytest

from agent.harness.session import SessionManager
from coding_agent.core.model_access import ModelRegistry
from coding_agent.core.session import AuthStorage, create_agent_session
from coding_agent.core.settings import SettingsManager
from coding_agent.core.tool_selection import (
    resolve_tool_selection,
    tool_name_matches,
)


def test_defaults_without_entries() -> None:
    assert resolve_tool_selection(None) == ["read", "bash", "edit", "write"]


def test_plain_names_replace_the_defaults() -> None:
    assert resolve_tool_selection(["read", "grep"]) == ["read", "grep"]


def test_add_and_remove_entries_adjust_the_inherited_selection() -> None:
    assert resolve_tool_selection(["+grep", "-write"]) == [
        "read",
        "bash",
        "edit",
        "grep",
    ]


def test_cli_entries_apply_on_top_of_settings() -> None:
    assert resolve_tool_selection(["+grep"], ["read", "bash"]) == [
        "read",
        "bash",
        "grep",
    ]


def test_mixing_plain_and_directives_is_rejected() -> None:
    with pytest.raises(ValueError):
        resolve_tool_selection(["read", "+grep"])


def test_settings_round_trip_default_tools() -> None:
    manager = SettingsManager.in_memory()

    manager.set_default_tools(["+grep", "-write"])

    assert manager.get_default_tools() == ["+grep", "-write"]


def test_tool_patterns_match_names() -> None:
    assert tool_name_matches("read", ["re*"]) is True
    assert tool_name_matches("write", ["re*"]) is False
    assert tool_name_matches("mcp__radius__search", ["mcp__*"]) is True


def test_project_default_tools_overlay_global_selection() -> None:
    manager = SettingsManager.in_memory()
    manager.globalSettings["defaultTools"] = ["read", "bash"]
    manager.project_settings["defaultTools"] = ["+grep"]

    assert manager.get_default_tools() == ["read", "bash", "grep"]

    manager.project_settings["defaultTools"] = ["read"]
    assert manager.get_default_tools() == ["read"]


def test_session_expands_allowed_tool_patterns(tmp_path) -> None:
    async def build():
        auth = AuthStorage.in_memory()
        result = await create_agent_session(
            {
                "cwd": str(tmp_path),
                "agentDir": str(tmp_path / "agent"),
                "authStorage": auth,
                "modelRegistry": ModelRegistry.in_memory(auth),
                "settingsManager": SettingsManager.in_memory(),
                "sessionManager": SessionManager.in_memory(),
                "tools": ["re*"],
            }
        )
        session = result["session"]
        active = session.getActiveToolNames()
        session.dispose()
        return active

    active = asyncio.run(build())

    assert "read" in active
    assert "bash" not in active

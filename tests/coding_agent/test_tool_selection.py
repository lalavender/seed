"""默认工具与 +/- 条目的解析。"""

import pytest

from coding_agent.core.settings import SettingsManager
from coding_agent.core.tool_selection import resolve_tool_selection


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

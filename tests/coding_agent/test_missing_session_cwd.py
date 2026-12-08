"""缺失会话目录时的 Continue、Fork、Cancel 选项。"""

import asyncio

from coding_agent.core.settings import SettingsManager
from coding_agent.main import prompt_for_missing_session_cwd


def test_prompt_maps_fork(monkeypatch) -> None:
    async def fake_selector(_settings, _message, _options):
        return "fork"

    monkeypatch.setattr(
        "coding_agent.main.show_startup_selector", fake_selector, raising=True
    )
    issue = {
        "sessionFile": "/tmp/session.jsonl",
        "sessionCwd": "/missing",
        "fallbackCwd": "/current",
    }

    action = asyncio.run(
        prompt_for_missing_session_cwd(issue, SettingsManager.in_memory())
    )

    assert action == "fork"


def test_prompt_maps_cancel_to_none(monkeypatch) -> None:
    async def fake_selector(_settings, _message, _options):
        return None

    monkeypatch.setattr(
        "coding_agent.main.show_startup_selector", fake_selector, raising=True
    )
    issue = {
        "sessionFile": "/tmp/session.jsonl",
        "sessionCwd": "/missing",
        "fallbackCwd": "/current",
    }

    action = asyncio.run(
        prompt_for_missing_session_cwd(issue, SettingsManager.in_memory())
    )

    assert action is None

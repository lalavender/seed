"""End-to-end smoke checks for the coding_agent port.

Covers the pieces that bind modules together: tool execution, session creation
through the SDK, the RPC JSONL framing, the CLI surface and the theme registry.
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import get_args

import pytest

from agent.harness.session import SessionManager
from agent.types import ThinkingLevel
from ai.providers.schema.model import MODEL_THINKING_LEVELS
from coding_agent.cli.args import parse_args
from coding_agent.core.model_access import ModelRegistry
from coding_agent.core.session import AuthStorage
from coding_agent.core.settings import SettingsManager
from coding_agent.core.tools import create_all_tools
from coding_agent.modes.interactive.components.selectors.settings_selector import (
    THINKING_DESCRIPTIONS,
)
from coding_agent.modes.rpc.jsonl import serialize_json_line
from coding_agent.theme import get_available_themes, init_theme

REPO_ROOT = Path(__file__).resolve().parents[2]


def _execute(tool, params) -> dict:
    return asyncio.run(tool.execute("call-1", params))


def _text(result: dict) -> str:
    return "\n".join(
        block.get("text", "")
        for block in result["content"]
        if block.get("type") == "text"
    )


def test_tools_read_write_edit(tmp_path: Path) -> None:
    tools = create_all_tools(str(tmp_path))
    target = tmp_path / "sample.txt"
    target.write_text("one\ntwo\nthree\n", encoding="utf-8")

    read = _execute(tools["read"], {"path": str(target)})
    assert "one" in _text(read)

    written = _execute(
        tools["write"], {"path": str(tmp_path / "new.txt"), "content": "hello"}
    )
    assert (tmp_path / "new.txt").read_text(encoding="utf-8") == "hello"
    assert _text(written)

    _execute(
        tools["edit"],
        {"path": str(target), "edits": [{"oldText": "two", "newText": "TWO"}]},
    )
    assert "TWO" in target.read_text(encoding="utf-8")

    listed = _execute(tools["ls"], {"path": str(tmp_path)})
    assert "sample.txt" in _text(listed)


@pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep is not installed")
def test_tools_grep(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("alpha\nbeta\n", encoding="utf-8")
    result = _execute(
        create_all_tools(str(tmp_path))["grep"],
        {"pattern": "beta", "path": str(tmp_path)},
    )
    assert "beta" in _text(result)


def test_agent_session_sdk(tmp_path: Path) -> None:
    async def build():
        auth = AuthStorage.in_memory()
        registry = ModelRegistry.in_memory(auth)
        settings = SettingsManager.in_memory()
        session_manager = SessionManager.in_memory()
        from coding_agent.core.session import create_agent_session

        return await create_agent_session(
            {
                "cwd": str(tmp_path),
                "agentDir": str(tmp_path / "agent"),
                "authStorage": auth,
                "modelRegistry": registry,
                "settingsManager": settings,
                "sessionManager": session_manager,
                "tools": ["read"],
            }
        )

    result = asyncio.run(build())
    session = result["session"]
    assert session.getActiveToolNames() == ["read"]
    assert result.get("extensionsResult") is not None
    session.dispose()


def test_session_stats_include_usage_entries(tmp_path: Path) -> None:
    async def build():
        auth = AuthStorage.in_memory()
        registry = ModelRegistry.in_memory(auth)
        settings = SettingsManager.in_memory()
        session_manager = SessionManager.in_memory()
        from coding_agent.core.session import create_agent_session

        return await create_agent_session(
            {
                "cwd": str(tmp_path),
                "agentDir": str(tmp_path / "agent"),
                "authStorage": auth,
                "modelRegistry": registry,
                "settingsManager": settings,
                "sessionManager": session_manager,
                "tools": ["read"],
            }
        )

    result = asyncio.run(build())
    session = result["session"]
    session.sessionManager.append_usage(
        "subagent",
        "faux",
        "faux-1",
        {
            "input": 10,
            "output": 5,
            "cacheRead": 0,
            "cacheWrite": 0,
            "totalTokens": 15,
            "cost": {"total": 0.3},
        },
    )
    session.sessionManager.append_compaction(
        "summary",
        "leaf",
        10,
        usage={
            "input": 10,
            "output": 5,
            "cacheRead": 0,
            "cacheWrite": 0,
            "totalTokens": 15,
            "cost": {"total": 0.2},
        },
    )

    stats = session.getSessionStats()

    assert stats["cost"] == pytest.approx(0.5)
    assert stats["tokens"]["input"] == 20
    assert stats["tokens"]["total"] == 30
    assert stats["perModel"]["faux/faux-1"]["input"] == 10
    assert stats["perModel"]["faux/faux-1"]["cost"] == pytest.approx(0.3)
    session.dispose()


def test_rpc_jsonl_roundtrip() -> None:
    line = serialize_json_line(
        {"type": "response", "command": "get_state", "success": True}
    )
    assert line.endswith("\n") and line.count("\n") == 1
    assert json.loads(line)["success"] is True


def test_theme_registry() -> None:
    assert "dark" in get_available_themes()
    term = os.environ.get("TERM")
    init_theme("dark")
    # CI 环境可能没有 TERM，比较前后值才能验证导入主题没有副作用。
    assert os.environ.get("TERM") == term


def test_parse_args_help_and_version() -> None:
    args = parse_args(["--version", "-p", "hello"])
    assert args["version"] is True
    assert args["print"] is True
    assert args["messages"] == ["hello"]
    assert args["diagnostics"] == []


def test_thinking_levels_include_max() -> None:
    args = parse_args(["--thinking", "max"])
    assert args.get("thinking") == "max"
    assert args["diagnostics"] == []
    assert set(get_args(ThinkingLevel.__value__)) == set(MODEL_THINKING_LEVELS)
    assert set(THINKING_DESCRIPTIONS) == set(MODEL_THINKING_LEVELS)


def test_cli_version_subprocess() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "coding_agent", "--version"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0
    assert completed.stdout.strip()


def test_broken_extension_does_not_block_rpc_startup(tmp_path: Path) -> None:
    extension = tmp_path / "broken_extension.py"
    extension.write_text("import definitely_missing_module\n", encoding="utf-8")
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "coding_agent",
            "-ne",
            "-e",
            str(extension),
            "--mode",
            "rpc",
        ],
        input='{"id":"1","type":"hello"}\n',
        cwd=str(tmp_path),
        env={
            **os.environ,
            "SEED_CODING_AGENT_DIR": str(tmp_path / "agent"),
            "SEED_OFFLINE": "1",
            "SEED_SKIP_VERSION_CHECK": "1",
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0
    responses = [
        json.loads(line)
        for line in completed.stdout.splitlines()
        if line.strip().startswith("{")
    ]
    hello = next(resp for resp in responses if resp.get("command") == "hello")
    assert hello["success"] is True
    assert "broken_extension.py" in completed.stderr

"""bash 工具的执行测试。"""

import asyncio
from pathlib import Path

import pytest

from coding_agent.core.tools.bash import create_bash_tool


def _execute(tool, params, on_update=None):
    return asyncio.run(tool.execute("call-1", params, on_update=on_update))


def _text(result) -> str:
    return "\n".join(
        block.get("text", "")
        for block in result["content"]
        if block.get("type") == "text"
    )


def test_bash_streams_output_and_calls_updates(tmp_path: Path) -> None:
    updates = []

    async def fake_exec(_command, _cwd, options):
        options["onData"](b"first\n")
        options["onData"](b"second\n")
        return {"exitCode": 0}

    tool = create_bash_tool(str(tmp_path), {"operations": {"exec": fake_exec}})

    result = _execute(tool, {"command": "run"}, updates.append)

    text = _text(result)
    assert "first" in text
    assert "second" in text
    assert updates[0] == {"content": [], "details": None}
    assert any(
        "first" in block.get("text", "")
        for update in updates
        for block in update.get("content") or []
    )


def test_bash_applies_command_prefix(tmp_path: Path) -> None:
    captured = {}

    async def fake_exec(command, cwd, options):
        captured["command"] = command
        captured["cwd"] = cwd
        options["onData"](b"ok\n")
        return {"exitCode": 0}

    tool = create_bash_tool(
        str(tmp_path),
        {"command_prefix": "set -e", "operations": {"exec": fake_exec}},
    )

    result = _execute(tool, {"command": "echo hi"})

    assert captured["command"] == "set -e\necho hi"
    assert captured["cwd"] == str(tmp_path)
    assert _text(result) == "ok\n"


def test_bash_reports_non_zero_exit(tmp_path: Path) -> None:
    async def fake_exec(_command, _cwd, options):
        options["onData"](b"oops\n")
        return {"exitCode": 2}

    tool = create_bash_tool(str(tmp_path), {"operations": {"exec": fake_exec}})

    with pytest.raises(RuntimeError, match="Command exited with code 2") as error:
        _execute(tool, {"command": "run"})

    assert "oops" in str(error.value)


def test_bash_reports_timeout(tmp_path: Path) -> None:
    async def fake_exec(_command, _cwd, _options):
        raise RuntimeError("timeout:3")

    tool = create_bash_tool(str(tmp_path), {"operations": {"exec": fake_exec}})

    with pytest.raises(RuntimeError, match="Command timed out after 3 seconds"):
        _execute(tool, {"command": "run", "timeout": 3})


def test_bash_reports_abort(tmp_path: Path) -> None:
    async def fake_exec(_command, _cwd, _options):
        raise RuntimeError("aborted")

    tool = create_bash_tool(str(tmp_path), {"operations": {"exec": fake_exec}})

    with pytest.raises(RuntimeError, match="Command aborted"):
        _execute(tool, {"command": "run"})

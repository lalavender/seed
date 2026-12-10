"""PROC-001 回归测试：终止会话宿主的命令必须被拒绝。"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_process_contract.py"
SPEC = importlib.util.spec_from_file_location("check_process_contract", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
CONTRACT = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = CONTRACT
SPEC.loader.exec_module(CONTRACT)

CURRENT = 100


def table() -> list[CONTRACT.Process]:
    """模拟事故现场：app -> shell -> 检查器，另有 RPC 子进程。"""
    return [
        CONTRACT.Process(1, 0, "/sbin/launchd"),
        CONTRACT.Process(10, 1, "/Applications/seed.app/Contents/MacOS/seed"),
        CONTRACT.Process(50, 10, "/bin/zsh"),
        CONTRACT.Process(100, 50, "/usr/bin/python3 -m pytest"),
        CONTRACT.Process(
            110,
            10,
            "/Applications/seed.app/Contents/Resources/seed-runtime/python/bin/python3 "
            "-m coding_agent --mode rpc --session session.jsonl",
        ),
        CONTRACT.Process(200, 50, "/usr/bin/sleep 1"),
        CONTRACT.Process(300, 1, "/usr/bin/other"),
    ]


def test_killing_session_host_is_denied() -> None:
    """真实事故：目标 app 是检查器的祖先进程。"""
    decision = CONTRACT.decide_pid(10, table(), CURRENT)
    assert not decision.allowed
    assert "祖先进程" in decision.reason


def test_killing_rpc_sibling_is_denied() -> None:
    """同应用的 RPC 子进程也必须保护。"""
    decision = CONTRACT.decide_pid(110, table(), CURRENT)
    assert not decision.allowed
    assert "coding_agent" in decision.reason


def test_killing_self_is_denied() -> None:
    decision = CONTRACT.decide_pid(CURRENT, table(), CURRENT)
    assert not decision.allowed
    assert "检查器自身" in decision.reason


def test_killing_unrelated_process_is_allowed() -> None:
    decision = CONTRACT.decide_pid(200, table(), CURRENT)
    assert decision.allowed


def test_missing_process_is_denied() -> None:
    decision = CONTRACT.decide_pid(999, table(), CURRENT)
    assert not decision.allowed
    assert "无法读取" in decision.reason


def test_pid_one_is_denied() -> None:
    decision = CONTRACT.decide_pid(
        1, [CONTRACT.Process(100, 0, "/usr/bin/python3")], CURRENT
    )
    assert not decision.allowed
    assert "init" in decision.reason


def test_negative_pid_is_denied() -> None:
    decision = CONTRACT.decide_pid(-1, table(), CURRENT)
    assert not decision.allowed
    assert "进程组" in decision.reason


def test_kill_command_checks_each_pid() -> None:
    decision = CONTRACT.decide_command("kill -9 10", table(), CURRENT)
    assert not decision.allowed
    assert "祖先进程" in decision.reason


def test_kill_command_without_target_is_denied() -> None:
    decision = CONTRACT.decide_command("kill -9", table(), CURRENT)
    assert not decision.allowed
    assert "没有可检查" in decision.reason


def test_killall_seed_is_denied() -> None:
    decision = CONTRACT.decide_command("killall seed", table(), CURRENT)
    assert not decision.allowed


def test_killall_unrelated_name_is_allowed() -> None:
    decision = CONTRACT.decide_command("killall Dock", table(), CURRENT)
    assert decision.allowed


def test_pkill_regex_matching_seed_is_denied() -> None:
    decision = CONTRACT.decide_command("pkill 'se.*'", table(), CURRENT)
    assert not decision.allowed


def test_pkill_full_is_denied() -> None:
    decision = CONTRACT.decide_command("pkill -f coding_agent", table(), CURRENT)
    assert not decision.allowed
    assert "pkill -f" in decision.reason


def test_wrappers_are_denied() -> None:
    for command in (
        "sh -c 'kill 10'",
        "sudo kill 10",
        "xargs kill",
        "python3 -c 'import os; os.kill(10, 9)'",
    ):
        decision = CONTRACT.decide_command(command, table(), CURRENT)
        assert not decision.allowed, command


def test_osascript_quitting_seed_is_denied() -> None:
    decision = CONTRACT.decide_command(
        "osascript -e 'tell application id \"run.seed.desktop\" to quit'",
        table(),
        CURRENT,
    )
    assert not decision.allowed


def test_osascript_indirect_kill_is_denied() -> None:
    decision = CONTRACT.decide_command(
        "osascript -e 'do shell script \"kill 10\"'",
        table(),
        CURRENT,
    )
    assert not decision.allowed


def test_osascript_quitting_other_app_is_allowed() -> None:
    decision = CONTRACT.decide_command(
        "osascript -e 'tell application \"Finder\" to quit'",
        table(),
        CURRENT,
    )
    assert decision.allowed


def test_allowed_kill_for_unrelated_process() -> None:
    decision = CONTRACT.decide_command("kill 200", table(), CURRENT)
    assert decision.allowed


def test_cli_rejects_ancestor_of_checker() -> None:
    """CLI 端到端：pytest 进程是检查器子进程的祖先。"""
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--pid", str(os.getpid())],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 2
    assert "PROC-001" in result.stdout
    assert "拒绝" in result.stdout

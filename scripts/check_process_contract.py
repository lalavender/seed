#!/usr/bin/env python3
"""PROC-001 进程终止检查契约的预检器。

执行 kill / pkill / killall / osascript quit 之前先运行本脚本。
退出码 0 表示允许执行，2 表示契约限制，禁止执行。
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

CONTRACT = "PROC-001"
EXIT_ALLOWED = 0
EXIT_RESTRICTED = 2


@dataclass(frozen=True)
class Process:
    """ps 表中的一条进程记录。"""

    pid: int
    ppid: int
    command: str


@dataclass(frozen=True)
class Decision:
    """一次检查的结论。"""

    allowed: bool
    reason: str


def _first_token(command: str) -> str:
    stripped = command.strip()
    if not stripped:
        return ""
    return stripped.split(None, 1)[0]


def _protected(process: Process) -> str | None:
    """返回进程受保护的类别；None 表示不是契约保护的会话宿主。"""
    command = process.command
    name = Path(_first_token(command)).name
    if "-m coding_agent" in command:
        return "coding_agent 进程"
    if "/seed.app/" in command or name == "seed":
        return "seed 桌面端进程"
    if "seed-runtime" in command:
        return "seed-runtime 进程"
    if name == "seed-desktop":
        return "seed-desktop 进程"
    return None


def _process_map(processes: list[Process]) -> dict[int, Process]:
    return {process.pid: process for process in processes}


def _ancestors(processes: list[Process], pid: int) -> set[int]:
    by_pid = _process_map(processes)
    result: set[int] = set()
    current = pid
    while current in by_pid and current not in result:
        result.add(current)
        current = by_pid[current].ppid
    return result


def decide_pid(target: int, processes: list[Process], current_pid: int) -> Decision:
    """判断终止单个 PID 是否受契约限制。"""
    if target <= 0:
        return Decision(False, "目标是进程组或系统进程，无法确认不会影响会话宿主")
    if target == 1:
        return Decision(False, "目标是系统 init 进程")
    if target == current_pid:
        return Decision(False, "目标是检查器自身")
    if target in _ancestors(processes, current_pid):
        return Decision(False, f"PID {target} 是当前进程的祖先进程")
    process = _process_map(processes).get(target)
    if process is None:
        return Decision(False, f"无法读取 PID {target} 的进程信息")
    protected = _protected(process)
    if protected is not None:
        return Decision(False, f"PID {target} 是 {protected}")
    return Decision(True, f"PID {target} 不在受保护范围")


def decide_pids(
    targets: list[int], processes: list[Process], current_pid: int
) -> Decision:
    """判断一组 PID 是否都允许终止。"""
    if not targets:
        return Decision(False, "没有可检查的 PID")
    for target in targets:
        decision = decide_pid(target, processes, current_pid)
        if not decision.allowed:
            return decision
    return Decision(True, f"{len(targets)} 个 PID 均不在受保护范围")


def _parse_kill_targets(arguments: list[str]) -> tuple[list[int], str | None]:
    """从 kill 参数中提取 PID；无法确认时返回错误。"""
    targets: list[int] = []
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if argument == "--":
            for value in arguments[index + 1 :]:
                try:
                    targets.append(int(value))
                except ValueError:
                    return [], f"无法识别 PID {value!r}"
            return targets, None
        if argument in {"-s", "--signal"}:
            if index + 1 >= len(arguments):
                return [], "缺少信号参数"
            index += 2
            continue
        if argument.startswith("-") and argument != "-":
            index += 1
            continue
        try:
            targets.append(int(argument))
        except ValueError:
            return [], f"无法识别 PID {argument!r}"
        index += 1
    return targets, None


def decide_pattern(
    kind: str,
    arguments: list[str],
    processes: list[Process],
    current_pid: int,
) -> Decision:
    """判断 pkill / killall 的目标模式是否可能影响会话宿主。"""
    if kind == "pkill" and ("-f" in arguments or "--full" in arguments):
        return Decision(False, "pkill -f 会匹配命令行自身；请逐个 PID 检查")
    pattern = ""
    for argument in reversed(arguments):
        if not argument.startswith("-"):
            pattern = argument
            break
    if not pattern:
        return Decision(False, f"{kind} 没有可检查的目标名")
    try:
        matcher = re.compile(pattern)
    except re.error:
        return Decision(False, f"无法解析目标模式 {pattern!r}")
    matches = [
        process
        for process in processes
        if matcher.search(Path(_first_token(process.command)).name)
    ]
    if not matches:
        return Decision(True, f"当前没有匹配 {pattern!r} 的进程")
    for process in matches:
        decision = decide_pid(process.pid, processes, current_pid)
        if not decision.allowed:
            return decision
    return Decision(True, f"{len(matches)} 个匹配进程均不在受保护范围")


def decide_command(
    command: str, processes: list[Process], current_pid: int
) -> Decision:
    """判断一条终止命令是否受契约限制。"""
    try:
        tokens = shlex.split(command)
    except ValueError:
        return Decision(False, "无法解析命令引号")
    if not tokens:
        return Decision(False, "命令为空")
    name = Path(tokens[0]).name
    if name in {"sh", "bash", "zsh", "sudo", "env", "xargs", "python", "python3"}:
        return Decision(False, f"{name} 可能包装终止命令；按契约不执行")
    if name == "kill":
        targets, error = _parse_kill_targets(tokens[1:])
        if error is not None:
            return Decision(False, error)
        return decide_pids(targets, processes, current_pid)
    if name in {"pkill", "killall"}:
        return decide_pattern(name, tokens[1:], processes, current_pid)
    if name == "osascript":
        script = " ".join(tokens[1:]).lower()
        if "do shell script" in script or "kill" in script:
            return Decision(False, "AppleScript 可能间接终止进程；按契约不执行")
        if "quit" in script and ("seed" in script or "run.seed.desktop" in script):
            return Decision(False, "AppleScript 正在退出 seed 会话宿主")
        if "quit" in script:
            return Decision(True, "AppleScript 未指向 seed")
        return Decision(False, "无法确认 AppleScript 是否终止进程；按契约不执行")
    if "kill" in command.lower():
        return Decision(False, "无法识别的终止命令；按契约不执行")
    return Decision(False, "不在契约允许的终止命令范围内；按契约不执行")


def read_processes() -> list[Process]:
    """读取当前进程表；读取失败时返回空表，由调用方按受限处理。"""
    commands = (
        ["ps", "-axo", "pid=,ppid=,command="],
        ["ps", "-eo", "pid=,ppid=,args="],
    )
    for command in commands:
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, check=False
            )
        except OSError:
            continue
        if result.returncode != 0:
            continue
        processes: list[Process] = []
        for line in result.stdout.splitlines():
            parts = line.split(None, 2)
            if len(parts) != 3:
                continue
            try:
                pid = int(parts[0])
                ppid = int(parts[1])
            except ValueError:
                continue
            processes.append(Process(pid, ppid, parts[2]))
        if processes:
            return processes
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=f"{CONTRACT} 进程终止预检：返回 0 才允许执行。"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--pid", type=int, action="append", dest="pids", help="待终止的 PID，可重复"
    )
    group.add_argument("--command", help="待执行的完整终止命令")
    args = parser.parse_args(argv)

    processes = read_processes()
    if not processes:
        print(f"{CONTRACT} 拒绝：无法读取进程表，按契约不执行")
        return EXIT_RESTRICTED

    if args.command is not None:
        decision = decide_command(args.command, processes, os.getpid())
    else:
        decision = decide_pids(args.pids or [], processes, os.getpid())

    if decision.allowed:
        print(f"{CONTRACT} 允许：{decision.reason}")
        return EXIT_ALLOWED

    print(f"{CONTRACT} 拒绝：{decision.reason}")
    print("禁止执行终止命令；请报告限制并等待用户处理。")
    return EXIT_RESTRICTED


if __name__ == "__main__":
    raise SystemExit(main())

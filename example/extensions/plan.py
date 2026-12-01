"""``/plan`` 扩展：只读计划模式。

计划模式开启时，agent 只能读取代码并制定计划，不能修改任何文件。写文件、
编辑文件和可能产生写入的 bash 命令都会被 ``tool_call`` 钩子拦截。退出计划
模式后恢复正常修改能力。

命令：

- ``/plan``：切换计划模式。
- ``/plan on`` / ``/plan off``：显式开启或关闭。
- ``/plan status``：查看当前状态。
- ``/plan <任务>``：开启计划模式并立即请求为该任务制定计划。

计划模式状态写入会话自定义条目，恢复会话时自动还原。
"""

from __future__ import annotations

import os
import shlex
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from coding_agent.core.extensions.types import (
        BeforeAgentStartEvent,
        ExtensionAPI,
        ExtensionCommandContext,
        ExtensionContext,
        SessionStartEvent,
        ToolCallEvent,
    )

PLAN_ENTRY_TYPE = "plan_mode"
PLAN_STATUS_KEY = "plan"

READ_ONLY_TOOLS = frozenset({"read", "grep", "find", "ls"})

READ_ONLY_COMMANDS = frozenset(
    {
        "basename",
        "cat",
        "cmp",
        "comm",
        "df",
        "diff",
        "dirname",
        "du",
        "echo",
        "file",
        "find",
        "git",
        "grep",
        "head",
        "id",
        "ls",
        "printf",
        "ps",
        "pwd",
        "readlink",
        "realpath",
        "rg",
        "stat",
        "tail",
        "uname",
        "wc",
        "which",
        "whoami",
    }
)

GIT_READ_ONLY_SUBCOMMANDS = frozenset(
    {
        "blame",
        "cat-file",
        "describe",
        "diff",
        "for-each-ref",
        "grep",
        "help",
        "log",
        "ls-files",
        "ls-tree",
        "merge-base",
        "name-rev",
        "rev-parse",
        "shortlog",
        "show",
        "show-ref",
        "status",
        "version",
        "whatchanged",
    }
)

SHELL_METACHARACTERS = (";", "|", ">", "<", "`", "$(", "\n", "\r", "&")

FIND_WRITE_FLAGS = frozenset(
    {
        "-delete",
        "-exec",
        "-execdir",
        "-fls",
        "-fprint",
        "-fprint0",
        "-fprintf",
        "-ok",
        "-okdir",
    }
)


def extension(api: ExtensionAPI) -> None:
    """注册 ``/plan`` 命令、计划模式提示词和工具拦截器。"""
    plan_mode = False

    def persist() -> None:
        api.appendEntry(PLAN_ENTRY_TYPE, {"enabled": plan_mode})

    def set_mode(enabled: bool, ctx: ExtensionContext) -> None:
        nonlocal plan_mode
        plan_mode = enabled
        persist()
        ctx.ui.setStatus(PLAN_STATUS_KEY, "Plan mode" if enabled else None)

    async def handle_command(args: str, ctx: ExtensionCommandContext) -> None:
        text = args.strip()

        if not text:
            set_mode(not plan_mode, ctx)
            ctx.ui.notify(
                "已进入 plan 模式：只能读取代码并制定计划，文件修改已禁用。"
                if plan_mode
                else "已退出 plan 模式：允许修改文件。",
                "info",
            )
            return

        if text == "on":
            set_mode(True, ctx)
            ctx.ui.notify(
                "已进入 plan 模式：只能读取代码并制定计划，文件修改已禁用。", "info"
            )
            return

        if text == "off":
            set_mode(False, ctx)
            ctx.ui.notify("已退出 plan 模式：允许修改文件。", "info")
            return

        if text == "status":
            ctx.ui.notify(
                "Plan 模式：开启" if plan_mode else "Plan 模式：关闭",
                "info",
            )
            return

        set_mode(True, ctx)
        ctx.ui.notify("已进入 plan 模式并开始制定计划。", "info")
        api.sendUserMessage(
            _plan_prompt(text),
            {"deliverAs": "followUp"},
        )

    def on_session_start(_event: SessionStartEvent, ctx: ExtensionContext) -> None:
        nonlocal plan_mode
        plan_mode = _restore_plan(ctx.sessionManager.get_branch())
        ctx.ui.setStatus(PLAN_STATUS_KEY, "Plan mode" if plan_mode else None)
        if plan_mode:
            ctx.ui.notify("已恢复 plan 模式：文件修改仍然禁用。", "info")

    def on_before_agent_start(
        event: BeforeAgentStartEvent, _ctx: ExtensionContext
    ) -> dict[str, str] | None:
        if not plan_mode:
            return None
        return {"systemPrompt": f"{event['systemPrompt']}\n\n{_plan_block()}"}

    def on_tool_call(
        event: ToolCallEvent, _ctx: ExtensionContext
    ) -> dict[str, object] | None:
        if not plan_mode:
            return None

        tool_name = event["toolName"]
        if tool_name == "bash":
            command = str(event["input"].get("command") or "")
            if _is_read_only_bash(command):
                return None
            return {
                "block": True,
                "reason": (
                    "Plan mode is active: this bash command is not read-only, so it "
                    "was blocked. Use read-only commands for inspection, or ask the "
                    "user to run /plan off before modifying files."
                ),
            }

        if tool_name in READ_ONLY_TOOLS:
            return None

        return {
            "block": True,
            "reason": (
                f"Plan mode is active: tool '{tool_name}' may modify files or state, "
                "so it was blocked. Only read-only tools are allowed. The user must "
                "run /plan off before implementation."
            ),
        }

    api.registerCommand(
        "plan",
        {
            "description": "切换只读计划模式：只能读取代码并制定计划",
            "handler": handle_command,
        },
    )
    api.on("session_start", on_session_start)
    api.on("before_agent_start", on_before_agent_start)
    api.on("tool_call", on_tool_call)


# ============================================================================
# 辅助函数
# ============================================================================


def _restore_plan(entries: list[dict[str, object]]) -> bool:
    """从会话分支中找到最后一个计划模式条目并还原。"""
    for entry in reversed(entries):
        if entry.get("type") != "custom" or entry.get("customType") != PLAN_ENTRY_TYPE:
            continue
        data = entry.get("data")
        if not isinstance(data, dict):
            return False
        return data.get("enabled") is True
    return False


def _plan_block() -> str:
    return (
        "<plan_mode>\n"
        "PLAN MODE IS ACTIVE. This overrides normal implementation behavior.\n\n"
        "Rules:\n"
        "- Inspect the codebase with read-only tools only (read, grep, find, ls).\n"
        "- Do not create, edit, delete, move, or rename any file.\n"
        "- Do not run bash commands that write to disk or update git state.\n"
        "- Produce a concrete implementation plan: files to change, ordered steps, "
        "risks, open questions, and verification steps.\n"
        "- Do not write the plan to a file. Present it in your response.\n"
        "- Stop after presenting the plan. The user must run /plan off before "
        "implementation.\n"
        "- Do not call goal_update, goal_plan, or goal_task while plan mode is "
        "active.\n"
        "</plan_mode>"
    )


def _plan_prompt(task: str) -> str:
    return (
        "Create an implementation plan for the task below. Plan mode is active: "
        "do not modify any files.\n\n"
        f"Task: {task}\n\n"
        "Inspect the relevant code with read-only tools, then present a concrete "
        "plan with:\n"
        "- files to change\n"
        "- ordered implementation steps\n"
        "- risks and open questions\n"
        "- verification steps\n\n"
        "Do not write code or modify files. Stop after presenting the plan."
    )


def _is_read_only_bash(command: str) -> bool:
    """判断 bash 命令是否只读取数据。

    这里采用保守的允许列表：包含管道、重定向、命令替换或多条命令的输入
    一律拒绝。计划模式宁可少执行命令，也不允许意外的文件写入。
    """
    if not command.strip():
        return False
    if any(character in command for character in SHELL_METACHARACTERS):
        return False

    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        return False
    if not tokens:
        return False

    executable = os.path.basename(tokens[0])
    if executable not in READ_ONLY_COMMANDS:
        return False

    args = tokens[1:]
    if executable == "find" and any(arg in FIND_WRITE_FLAGS for arg in args):
        return False
    if executable == "rg" and any(
        arg == "--pre"
        or arg.startswith("--pre=")
        or arg == "--pre-glob"
        or arg.startswith("--pre-glob=")
        for arg in args
    ):
        return False
    if executable == "git":
        return _is_read_only_git(args)
    return True


def _is_read_only_git(args: list[str]) -> bool:
    if not args:
        return False
    if any(arg.startswith("--output") for arg in args):
        return False
    if any(arg.startswith("--open-files-in-pager") for arg in args):
        return False

    subcommand = args[0]
    rest = args[1:]
    if subcommand in GIT_READ_ONLY_SUBCOMMANDS:
        return True

    if subcommand == "branch":
        if not rest:
            return True
        forbidden = {
            "-c",
            "-C",
            "-d",
            "-D",
            "-f",
            "-m",
            "-M",
            "--copy",
            "--delete",
            "--edit-description",
            "--force",
            "--move",
            "--set-upstream-to",
            "--unset-upstream",
        }
        for arg in rest:
            if arg in forbidden or arg.startswith("--set-upstream-to="):
                return False
            if (
                not arg.startswith("--")
                and arg.startswith("-")
                and any(flag in arg for flag in "cCdDfmM")
            ):
                return False
        return True

    if subcommand == "tag":
        return not rest or rest[0] in {
            "-l",
            "--list",
            "-n",
            "--contains",
            "--merged",
            "--no-merged",
            "--points-at",
        }
    if subcommand == "remote":
        return not rest or rest[0] in {"-v", "--verbose", "show", "get-url"}
    if subcommand == "stash":
        return bool(rest) and rest[0] in {"list", "show"}
    if subcommand == "config":
        return bool(rest) and rest[0] in {
            "--get",
            "--get-all",
            "--list",
            "-l",
        }
    if subcommand == "worktree":
        return bool(rest) and rest[0] == "list"
    if subcommand == "submodule":
        return bool(rest) and rest[0] in {"status", "summary"}
    return False

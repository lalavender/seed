"""自更新计划与执行。"""

import asyncio
import os
import shutil
import signal as signal_module
import sys
from pathlib import Path
from typing import Required, TypedDict

from agent.harness.messages import BRANCH_SUMMARY_PREFIX as BRANCH_SUMMARY_PREFIX
from agent.harness.messages import BRANCH_SUMMARY_SUFFIX as BRANCH_SUMMARY_SUFFIX
from agent.harness.messages import (
    COMPACTION_SUMMARY_PREFIX as COMPACTION_SUMMARY_PREFIX,
)
from agent.harness.messages import (
    COMPACTION_SUMMARY_SUFFIX as COMPACTION_SUMMARY_SUFFIX,
)
from agent.harness.messages import bash_execution_to_text as bash_execution_to_text
from agent.harness.messages import convert_to_llm as convert_to_llm
from agent.harness.messages import (
    create_branch_summary_message as create_branch_summary_message,
)
from agent.harness.messages import (
    create_compaction_summary_message as create_compaction_summary_message,
)
from agent.harness.messages import create_custom_message as create_custom_message
from agent.types import BashExecutionMessage as BashExecutionMessage
from agent.types import BranchSummaryMessage as BranchSummaryMessage
from agent.types import CompactionSummaryMessage as CompactionSummaryMessage
from agent.types import CustomMessage as CustomMessage

from .app_config import APP_NAME, VERSION, get_package_json_path
from .env import SEED_DESKTOP
from .utils.shell import spawn_process
from .utils.version import (
    GITHUB_REPOSITORY,
    RELEASES_URL,
    get_latest_release,
    is_newer_package_version,
)


class SelfUpdateCommandStep(TypedDict, total=False):
    """自更新命令的一个步骤。"""

    command: str
    args: list[str]
    display: str


class SelfUpdateCommand(SelfUpdateCommandStep, total=False):
    """自更新命令：一个或多个步骤。"""

    steps: list[SelfUpdateCommandStep]


class SelfUpdatePlan(TypedDict, total=False):
    """自更新计划；``shouldRun`` 为假时表示无需更新。"""

    version: Required[str]
    tag: Required[str]
    shouldRun: Required[bool]
    url: str
    note: str


def project_root() -> Path:
    """返回源码仓库根目录；安装包里退回 site-packages。"""
    return Path(get_package_json_path()).parent


def detect_install_method() -> str:
    """判断当前 seed 的安装方式：desktop、git、uv 或 pip。"""
    if os.environ.get(SEED_DESKTOP):
        return "desktop"
    root = project_root()
    if (root / ".git").exists():
        return "git"
    if shutil.which("uv"):
        return "uv"
    return "pip"


def get_self_update_unavailable_instruction(
    install_method: str, plan: SelfUpdatePlan
) -> str:
    """返回无法自动更新时的提示文本。"""
    if install_method == "desktop":
        return "This installation is managed by the desktop app. Use its update button."
    return f"Update {APP_NAME} {plan['version']} manually from {RELEASES_URL}."


async def get_self_update_plan(force: bool) -> SelfUpdatePlan:
    """查询 GitHub 最新发布并生成自更新计划。"""
    try:
        latest_release = await get_latest_release(VERSION)
    except Exception as error:
        raise RuntimeError(
            f"Could not determine latest {APP_NAME} version: {error}"
        ) from error
    if not latest_release:
        raise RuntimeError(f"Could not determine latest {APP_NAME} version.")

    latest_version = latest_release.get("version")
    if not latest_version:
        raise RuntimeError(f"Could not determine latest {APP_NAME} version.")

    plan: SelfUpdatePlan = {
        "version": latest_version,
        "tag": latest_release.get("tag") or latest_version,
        "shouldRun": force or is_newer_package_version(latest_version, VERSION),
    }
    url = latest_release.get("url")
    if url:
        plan["url"] = url
    note = latest_release.get("note")
    if note:
        plan["note"] = note
    return plan


def get_self_update_command(
    install_method: str, plan: SelfUpdatePlan
) -> SelfUpdateCommand | None:
    """按安装方式返回更新命令；无法自动更新时返回 ``None``。"""
    if install_method == "desktop":
        return None

    if install_method == "git":
        root = str(project_root())
        remote = f"https://github.com/{GITHUB_REPOSITORY}.git"
        steps: list[SelfUpdateCommandStep] = [
            {
                "command": "git",
                "args": ["-C", root, "fetch", remote],
                "display": f"git -C {root} fetch {remote}",
            },
            {
                "command": "git",
                "args": ["-C", root, "merge", "--ff-only", "FETCH_HEAD"],
                "display": f"git -C {root} merge --ff-only FETCH_HEAD",
            },
        ]
        if shutil.which("uv") and (Path(root) / "uv.lock").exists():
            steps.append(
                {
                    "command": "uv",
                    "args": ["sync", "--directory", root],
                    "display": f"uv sync --directory {root}",
                }
            )
        return {"steps": steps}

    tag = plan.get("tag") or plan["version"]
    source = f"git+https://github.com/{GITHUB_REPOSITORY}.git@{tag}"
    if install_method == "uv" and shutil.which("uv"):
        return {
            "steps": [
                {
                    "command": "uv",
                    "args": [
                        "pip",
                        "install",
                        "--python",
                        sys.executable,
                        "--upgrade",
                        source,
                    ],
                    "display": "uv pip install --upgrade seed",
                }
            ]
        }
    if install_method == "pip":
        return {
            "steps": [
                {
                    "command": sys.executable,
                    # -E 忽略 PYTHONPATH/PYTHONHOME，-P 不把工作目录放进 sys.path。
                    # 否则在任意工作区运行都会让工作区的 pip/ 等同名包顶替真正的 pip；
                    # 不用 -I，因为它还会屏蔽用户 site，pip 装在用户目录时就找不到了。
                    "args": ["-E", "-P", "-m", "pip", "install", "--upgrade", source],
                    "display": "pip install --upgrade seed",
                }
            ]
        }
    return None


async def run_self_update(command: SelfUpdateCommand) -> None:
    """依次执行自更新命令的每个步骤。"""
    for step in command.get("steps") or [command]:
        step_command = step.get("command")
        step_args = step.get("args")
        if step_command is None or step_args is None:
            raise RuntimeError("Invalid self-update command step")
        process = spawn_process(step_command, step_args, {"stdio": "inherit"})
        return_code = await asyncio.to_thread(process.wait)
        if return_code == 0:
            continue
        display = step.get("display") or " ".join([step_command, *step_args])
        if return_code < 0:
            raise RuntimeError(
                f"{display} terminated by signal {signal_module.Signals(-return_code).name}"
            )
        raise RuntimeError(f"{display} exited with code {return_code}")

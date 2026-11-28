"""自身更新：安装方式检测、更新命令构造与执行。"""

import asyncio
import signal as signal_module
from typing import Required, TypedDict

from ..config import APP_NAME, PACKAGE_NAME, VERSION
from ..utils.child_process import spawn_process
from ..utils.version_check import get_latest_pi_release, is_newer_package_version


class SelfUpdateCommandStep(TypedDict, total=False):
    """自更新命令的一个步骤。"""

    command: str
    args: list[str]
    display: str


class SelfUpdateCommand(SelfUpdateCommandStep, total=False):
    """自更新命令：一个或多个步骤。"""

    steps: list[SelfUpdateCommandStep]


type SelfUpdatePackageTarget = str | dict[str, str]


class SelfUpdatePlan(TypedDict, total=False):
    """自更新计划；``shouldRun`` 为假时表示无需更新。"""

    packageName: Required[str]
    installSpec: Required[str]
    version: Required[str]
    shouldRun: Required[bool]
    note: str


def detect_install_method() -> str:
    """判断安装方式；Python 移植版始终返回 ``"unknown"``。"""
    return "unknown"


def get_self_update_command(
    package_name: str,
    npm_command: list[str] | None = None,
    update_package_target: SelfUpdatePackageTarget | None = None,
) -> SelfUpdateCommand | None:
    """返回自更新命令；Python 移植版不由 npm 管理，始终返回 ``None``。"""
    return None


def get_self_update_unavailable_instruction(
    package_name: str,
    npm_command: list[str] | None = None,
    update_package_target: SelfUpdatePackageTarget | None = None,
) -> str:
    """返回自更新不可用时的提示文本。"""
    target = _normalize_self_update_package_target(
        update_package_target or package_name
    )
    return f"Update {target['installSpec']} using the package manager, wrapper, or source checkout that provides this installation."


async def get_self_update_plan(force: bool) -> SelfUpdatePlan:
    """查询最新版本并生成自更新计划。"""
    try:
        latest_release = await get_latest_pi_release(VERSION)
    except Exception as error:
        raise RuntimeError(
            f"Could not determine latest {APP_NAME} version: {error}"
        ) from error
    if not latest_release:
        raise RuntimeError(f"Could not determine latest {APP_NAME} version.")

    latest_version = latest_release.get("version")
    if not latest_version:
        raise RuntimeError(f"Could not determine latest {APP_NAME} version.")

    package_name = latest_release.get("packageName") or PACKAGE_NAME
    install_spec = f"{package_name}@{latest_version}"
    if (
        force
        or package_name != PACKAGE_NAME
        or is_newer_package_version(latest_version, VERSION)
    ):
        plan: SelfUpdatePlan = {
            "packageName": package_name,
            "installSpec": install_spec,
            "version": latest_version,
            "shouldRun": True,
        }
        note = latest_release.get("note")
        if note:
            plan["note"] = note
        return plan

    return {
        "packageName": package_name,
        "installSpec": install_spec,
        "version": latest_version,
        "shouldRun": False,
    }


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


def _normalize_self_update_package_target(
    target: SelfUpdatePackageTarget,
) -> dict[str, str]:
    if isinstance(target, str):
        return {"packageName": target, "installSpec": target}
    return {
        "packageName": target["packageName"],
        "installSpec": target.get("installSpec", target["packageName"]),
    }

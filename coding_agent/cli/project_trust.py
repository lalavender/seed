"""为扩展提供命令行项目信任交互。"""

import sys
from typing import TypedDict, cast

from coding_agent.utils.ansi import chalk

from ..core.extensions.types import ExtensionMode, ProjectTrustContext
from ..core.project_trust import AppMode
from ..core.settings_manager import SettingsManager
from .startup_ui import show_startup_input, show_startup_selector


class ProjectTrustContextOptions(TypedDict):
    """创建项目信任上下文所需的运行时信息。"""

    cwd: str
    mode: AppMode
    settingsManager: SettingsManager
    hasUI: bool


def create_project_trust_context(
    options: ProjectTrustContextOptions,
) -> ProjectTrustContext:
    """创建扩展可用的项目信任交互上下文。"""

    async def select(title: str, select_options: list[str]) -> str | None:
        if not options["hasUI"]:
            return None
        if options["mode"] != "interactive":
            return None
        result = await show_startup_selector(
            options["settingsManager"],
            title,
            [{"label": option, "value": option} for option in select_options],
        )
        return result if isinstance(result, str) else None

    async def confirm(title: str, message: str) -> bool:
        if not options["hasUI"]:
            return False
        if options["mode"] != "interactive":
            return False
        result = await show_startup_selector(
            options["settingsManager"],
            f"{title}\n{message}",
            [
                {"label": "Yes", "value": True},
                {"label": "No", "value": False},
            ],
        )
        return result if isinstance(result, bool) else False

    async def input(title: str, placeholder: str | None = None) -> str | None:
        if not options["hasUI"]:
            return None
        if options["mode"] != "interactive":
            return None
        return await show_startup_input(options["settingsManager"], title, placeholder)

    def notify(message: str, type: str = "info") -> None:
        if options["mode"] != "interactive":
            color = (
                chalk.red
                if type == "error"
                else chalk.yellow
                if type == "warning"
                else chalk.cyan
            )
            print(color(message), file=sys.stderr)

    return {
        "cwd": options["cwd"],
        "mode": cast(
            "ExtensionMode",
            "tui" if options["mode"] == "interactive" else options["mode"],
        ),
        "hasUI": options["hasUI"],
        "ui": {
            "select": select,
            "confirm": confirm,
            "input": input,
            "notify": notify,
        },
    }

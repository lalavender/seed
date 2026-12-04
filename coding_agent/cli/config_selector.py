"""启动配置选择 TUI。"""

import asyncio
import sys
from typing import TypedDict

from ui.tui import TUI, ProcessTerminal

from ..core.package_manager import ResolvedPaths
from ..core.settings import SettingsManager
from ..modes.interactive.components.selectors.config_selector import (
    ConfigSelectorComponent,
)
from ..modes.interactive.theme.theme import init_theme, stop_theme_watcher


class ConfigSelectorOptions(TypedDict):
    """配置选择器所需的运行时对象与路径。"""

    resolvedPaths: ResolvedPaths
    settingsManager: SettingsManager
    cwd: str
    agentDir: str


async def select_config(options: ConfigSelectorOptions) -> None:
    """显示 TUI 配置选择器，关闭后返回。"""
    # Initialize theme before showing TUI
    init_theme(options["settingsManager"].get_theme(), True)

    ui = TUI(ProcessTerminal())
    future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    resolved = False

    def on_close() -> None:
        nonlocal resolved
        if not resolved:
            resolved = True
            ui.stop()
            stop_theme_watcher()
            if not future.done():
                future.set_result(None)

    def on_exit() -> None:
        ui.stop()
        stop_theme_watcher()
        sys.exit(0)

    selector = ConfigSelectorComponent(
        options["resolvedPaths"],
        options["settingsManager"],
        options["cwd"],
        options["agentDir"],
        on_close,
        on_exit,
        lambda: ui.request_render(),
        ui.terminal_size()[1],
    )

    ui.add_child(selector)
    ui.set_focus(selector.get_resource_list())
    ui.start()
    await future

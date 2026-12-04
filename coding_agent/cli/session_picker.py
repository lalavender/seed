"""启动会话选择 TUI。"""

import asyncio
import sys
from collections.abc import Awaitable, Callable

from agent.harness.session import SessionInfo, SessionListProgress
from ui.tui import set_keybindings

from ..core.settings import SettingsManager
from ..core.workspace import KeybindingsManager
from ..modes.interactive.components.selectors.session_selector import (
    SessionSelectorComponent,
)
from .startup_ui import create_startup_tui, start_startup_tui

SessionsLoader = Callable[[SessionListProgress | None], Awaitable[list[SessionInfo]]]


async def select_session(
    current_sessions_loader: SessionsLoader,
    all_sessions_loader: SessionsLoader,
    settings_manager: SettingsManager,
) -> str | None:
    """显示 TUI 会话选择器；取消时返回 ``None``。"""
    ui = await create_startup_tui(settings_manager)
    future: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
    keybindings = KeybindingsManager.create()
    set_keybindings(keybindings)
    resolved = False

    def on_select(path: str) -> None:
        nonlocal resolved
        if not resolved:
            resolved = True
            ui.stop()
            if not future.done():
                future.set_result(path)

    def on_cancel() -> None:
        nonlocal resolved
        if not resolved:
            resolved = True
            ui.stop()
            if not future.done():
                future.set_result(None)

    def on_exit() -> None:
        ui.stop()
        sys.exit(0)

    selector = SessionSelectorComponent(
        current_sessions_loader,
        all_sessions_loader,
        on_select,
        on_cancel,
        on_exit,
        lambda: ui.request_render(),
        {"showRenameHint": False, "keybindings": keybindings},
    )

    ui.add_child(selector)
    ui.set_focus(selector.get_session_list())
    start_startup_tui(ui, settings_manager)
    return await future

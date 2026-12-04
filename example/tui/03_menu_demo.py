"""菜单与设置页 demo: SelectList 选择 → SettingsList 改值 → 返回菜单。

运行：``uv run python example/tui/03_menu_demo.py``
操作：↑/↓ 选择，Enter 确认，Esc 返回/退出，Ctrl+C 退出。
"""

import asyncio

from _tty import require_tty

from ui.tui import (
    TUI,
    Container,
    ProcessTerminal,
    SelectItem,
    SelectList,
    SettingItem,
    SettingsList,
    SettingsListOptions,
    Text,
    matches_key,
)


class PlainSelectTheme:
    """SelectListTheme: 只做反显和暗色，颜色交给终端。"""

    def selected_text(self, text: str) -> str:
        return f"\x1b[7m{text}\x1b[0m"

    def description(self, text: str) -> str:
        return f"\x1b[2m{text}\x1b[0m"

    def scroll_info(self, text: str) -> str:
        return f"\x1b[2m{text}\x1b[0m"

    def no_match(self, text: str) -> str:
        return f"\x1b[2m{text}\x1b[0m"


class PlainSettingsTheme:
    """SettingsListTheme: label/value/description/cursor/hint。"""

    cursor = "> "

    def label(self, text: str, selected: bool) -> str:
        return f"\x1b[7m{text}\x1b[0m" if selected else text

    def value(self, text: str, selected: bool) -> str:
        return f"\x1b[36m{text}\x1b[0m" if selected else text

    def description(self, text: str) -> str:
        return f"\x1b[2m{text}\x1b[0m"

    def hint(self, text: str) -> str:
        return f"\x1b[2m{text}\x1b[0m"


async def main() -> None:
    require_tty()
    tui = TUI(ProcessTerminal())
    done = asyncio.Event()

    status = Text("", 1, 0)
    body = Container()

    tui.add_child(Text("Menu demo — ↑/↓ 选择，Enter 确认，Esc 返回，Ctrl+C 退出", 1, 0))
    tui.add_child(body)
    tui.add_child(status)

    settings_items = [
        SettingItem(
            id="theme",
            label="Theme",
            current_value="dark",
            description="终端配色",
            values=["dark", "light"],
        ),
        SettingItem(
            id="verbose",
            label="Verbose logs",
            current_value="off",
            description="调试输出开关",
            values=["off", "on"],
        ),
    ]

    def show_menu() -> None:
        body.clear()
        menu = SelectList(
            [
                SelectItem(
                    value="settings", label="Settings", description="打开设置页"
                ),
                SelectItem(
                    value="credits", label="Credits", description="显示一行状态"
                ),
                SelectItem(value="quit", label="Quit"),
            ],
            5,
            PlainSelectTheme(),
        )

        def on_select(item: SelectItem) -> None:
            if item.value == "quit":
                done.set()
            elif item.value == "credits":
                status.set_text("Credits: pi-tui (Python port)")
                tui.request_render()
            else:
                show_settings()

        menu.set_on_select(on_select)
        menu.set_on_cancel(lambda: done.set())
        body.add_child(menu)
        tui.set_focus(menu)

    def show_settings() -> None:
        body.clear()

        def on_change(item_id: str, value: str) -> None:
            status.set_text(f"{item_id} → {value}")
            tui.request_render()

        def on_cancel() -> None:
            show_menu()

        settings = SettingsList(
            settings_items,
            8,
            PlainSettingsTheme(),
            on_change,
            on_cancel,
            SettingsListOptions(),
        )
        body.add_child(settings)
        tui.set_focus(settings)

    def onKey(data: str) -> dict[str, bool] | None:
        if matches_key(data, "ctrl+c"):
            done.set()
            return {"consume": True}
        return None

    tui.add_input_listener(onKey)
    show_menu()
    tui.start()
    try:
        await done.wait()
    finally:
        tui.stop()


if __name__ == "__main__":
    asyncio.run(main())

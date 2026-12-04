"""Overlay demo: 居中浮层（引用式覆盖主界面），确认后恢复焦点。

运行：``uv run python example/tui/06_overlay_demo.py``
操作：空格打开浮层，浮层内 ↑/↓ + Enter 选择，Esc 取消，Ctrl+C 退出。
"""

import asyncio

from _tty import require_tty

from ui.tui import (
    TUI,
    Box,
    Container,
    OverlayOptions,
    ProcessTerminal,
    SelectItem,
    SelectList,
    Spacer,
    Text,
    matches_key,
)


class PlainSelectTheme:
    def selected_text(self, text: str) -> str:
        return f"\x1b[7m{text}\x1b[0m"

    def description(self, text: str) -> str:
        return f"\x1b[2m{text}\x1b[0m"

    def scroll_info(self, text: str) -> str:
        return f"\x1b[2m{text}\x1b[0m"

    def no_match(self, text: str) -> str:
        return f"\x1b[2m{text}\x1b[0m"


async def main() -> None:
    require_tty()
    tui = TUI(ProcessTerminal())
    done = asyncio.Event()

    result = Text("尚未确认", 1, 0)

    main_view = Container()
    main_view.add_child(Text("Overlay demo — 空格打开浮层，Ctrl+C 退出", 1, 0))
    main_view.add_child(Spacer(1))
    main_view.add_child(Text("浮层是独立的一层，只覆盖屏幕中间，背景内容保留。", 1, 0))
    main_view.add_child(result)
    tui.add_child(main_view)

    def open_dialog() -> None:
        body = Box(
            padding_x=1,
            padding_y=0,
            bg_fn=lambda line: f"\x1b[48;5;238m{line}\x1b[0m",
        )
        body.add_child(Text("要执行这个操作吗？", 0, 0))

        list_view = SelectList(
            [
                SelectItem(value="yes", label="Yes", description="继续"),
                SelectItem(value="no", label="No", description="放弃"),
            ],
            3,
            PlainSelectTheme(),
        )

        def close(text: str) -> None:
            result.set_text(text)
            tui.hide_overlay()
            tui.request_render()

        list_view.set_on_select(lambda item: close(f"结果：{item.label}"))
        list_view.set_on_cancel(lambda: close("结果：已取消"))
        body.add_child(list_view)

        # anchor=center：浮层在视口中间；width 给固定宽度，内容自行换行
        tui.show_overlay(body, OverlayOptions(anchor="center", width=40))
        tui.set_focus(list_view)

    def onKey(data: str) -> dict[str, bool] | None:
        if matches_key(data, "ctrl+c"):
            done.set()
            return {"consume": True}
        if matches_key(data, "space") and not tui.has_overlay():
            open_dialog()
            return {"consume": True}
        return None

    tui.add_input_listener(onKey)
    tui.start()
    try:
        await done.wait()
    finally:
        tui.stop()


if __name__ == "__main__":
    asyncio.run(main())

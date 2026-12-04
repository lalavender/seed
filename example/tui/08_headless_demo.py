"""无终端渲染 demo: 用 VirtualTerminal 在内存里跑一个 TUI 并打印屏幕文本。

不需要 TTY，可直接放进测试或 CI：
``uv run python example/tui/08_headless_demo.py``
"""

import asyncio

from ui.tui.terminal_bases.virtual import VirtualTerminal

from ui.tui import (
    TUI,
    Box,
    Input,
    SelectItem,
    SelectList,
    Text,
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
    terminal = VirtualTerminal(columns=40, rows=10)
    tui = TUI(terminal)

    box = Box(padding_x=1, padding_y=0)
    box.add_child(Text("headless render", 0, 0))
    tui.add_child(box)

    menu = SelectList(
        [SelectItem("a", "Alpha", "第一个"), SelectItem("b", "Beta", "第二个")],
        3,
        PlainSelectTheme(),
    )
    tui.add_child(menu)
    tui.add_child(Input())
    tui.set_focus(menu)

    tui.start()
    await asyncio.sleep(0.05)  # 等第一次差分渲染写入 VirtualTerminal
    terminal.send_input("\x1b[B")  # ↓ 选中 Beta
    await asyncio.sleep(0.05)

    print("\n".join(line.rstrip() for line in terminal.get_viewport()))
    cursor = terminal.get_cursor_position()
    print(f"\n光标位置: x={cursor.x} y={cursor.y}")
    tui.stop()


if __name__ == "__main__":
    asyncio.run(main())

"""布局 demo: Box(内边距/背景) + Spacer + TruncatedText + 定时局部刷新。

运行：``uv run python example/tui/05_layout_demo.py``
操作：Ctrl+C 退出。窗口缩放时 TUI 会自动重排（SIGWINCH）。
"""

import asyncio
import time

from _tty import require_tty

from ui.tui import (
    TUI,
    Box,
    Container,
    ProcessTerminal,
    Spacer,
    Text,
    TruncatedText,
    matches_key,
)


async def main() -> None:
    require_tty()
    tui = TUI(ProcessTerminal())
    done = asyncio.Event()

    header = Box(
        padding_x=2,
        padding_y=0,
        bg_fn=lambda line: f"\x1b[48;5;236m{line}\x1b[0m",
    )
    header.add_child(Text("layout demo — Box / Spacer / TruncatedText", 0, 0))

    clock = Text("", 1, 0)
    long_line = TruncatedText(
        "这一行很长，TruncatedText 会按终端宽度截断而不会换行：" + "0123456789" * 12,
        1,
        0,
    )

    body = Container()
    body.add_child(Text("1) Box 带背景和内边距：", 1, 0))
    body.add_child(header)
    body.add_child(Spacer(1))
    body.add_child(Text("2) 每秒刷新的局部文本（只有这一行重绘）：", 1, 0))
    body.add_child(clock)
    body.add_child(Spacer(1))
    body.add_child(Text("3) 单行截断，不换行：", 1, 0))
    body.add_child(long_line)

    tui.add_child(body)

    async def tick() -> None:
        while not done.is_set():
            clock.set_text(
                f"    时间 {time.strftime('%H:%M:%S')} · 终端 {tui.terminal.columns}x{tui.terminal.rows}"
            )
            tui.request_render()
            await asyncio.sleep(1)

    def onKey(data: str) -> dict[str, bool] | None:
        if matches_key(data, "ctrl+c"):
            done.set()
            return {"consume": True}
        return None

    tui.add_input_listener(onKey)
    tui.start()
    ticker = asyncio.ensure_future(tick())
    try:
        await done.wait()
    finally:
        ticker.cancel()
        await asyncio.gather(ticker, return_exceptions=True)
        tui.stop()


if __name__ == "__main__":
    asyncio.run(main())

"""Demo_tui module."""

# demo_tui.py
import asyncio

from _tty import require_tty

from ui.tui import TUI, Input, ProcessTerminal, Text


async def main() -> None:
    require_tty()
    tui = TUI(ProcessTerminal())
    tui.add_child(Text("TUI demo — Enter 提交，Ctrl+C 退出"))
    field = Input()
    done = asyncio.Event()

    def on_key(data: str):
        if data == "\x03":
            done.set()
            return {"consume": True}
        return None

    field.set_on_submit(lambda value: done.set())
    tui.add_input_listener(on_key)
    tui.add_child(field)
    tui.set_focus(field)
    tui.start()
    try:
        await done.wait()
    finally:
        tui.stop()


asyncio.run(main())

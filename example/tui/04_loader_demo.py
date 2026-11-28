"""Loader demo: 旋转指示器 + 可取消长任务（Esc 触发 CancellableLoader.onAbort）。

运行：``uv run python example/tui/04_loader_demo.py``
操作：Esc 取消，Ctrl+C 退出。
"""

import asyncio

from _tty import require_tty

from ui.tui import (
    TUI,
    CancellableLoader,
    Container,
    ProcessTerminal,
    Text,
    matches_key,
)


async def main() -> None:
    require_tty()
    tui = TUI(ProcessTerminal())
    done = asyncio.Event()

    body = Container()
    tui.add_child(Text("Loader demo — Esc 取消任务，Ctrl+C 退出", 1, 0))
    tui.add_child(body)

    loader = CancellableLoader(
        tui,
        spinner_color_fn=lambda text: f"\x1b[36m{text}\x1b[0m",
        message_color_fn=lambda text: text,
        message="准备中…",
    )
    body.add_child(loader)
    loader.start()
    tui.set_focus(loader)

    finished = asyncio.Event()

    def finish(text: str) -> None:
        if finished.is_set():
            return
        finished.set()
        loader.stop()
        body.remove_child(loader)
        body.add_child(Text(text, 1, 0))
        tui.set_focus(None)
        tui.request_render()

    async def work() -> None:
        try:
            for step in range(1, 6):
                loader.set_message(f"处理第 {step}/5 步…")
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            finish("已取消：任务被中止")
            raise
        finish("完成：5 步全部处理完")

    task = asyncio.ensure_future(work())
    loader.on_abort = task.cancel

    def onKey(data: str) -> dict[str, bool] | None:
        if matches_key(data, "ctrl+c"):
            done.set()
            return {"consume": True}
        return None

    tui.add_input_listener(onKey)
    tui.start()
    try:
        await done.wait()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        tui.stop()


if __name__ == "__main__":
    asyncio.run(main())

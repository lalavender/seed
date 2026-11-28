"""输入诊断: 把收到的每个按键/转义序列原样显示在屏幕上，用来定位终端编码差异。

运行: ``uv run python example/tui/09_input_probe.py``
按 Ctrl+C / 方向键 / Esc，屏幕上会出现它们的 repr，同时追加写入
``/tmp/tui_input_probe.log``（退出后可以直接贴出来）。

退出: 匹配到 Ctrl+C，或收到 SIGINT，或按 Esc 两次。
"""

import asyncio
import json
import signal
import sys
from contextlib import suppress

from _tty import require_tty

from ui.tui import (
    TUI,
    Container,
    ProcessTerminal,
    Text,
    matches_key,
)


async def main() -> None:
    require_tty()
    terminal = ProcessTerminal()
    tui = TUI(terminal)
    done = asyncio.Event()
    lines: list[str] = []

    log_path = "/tmp/tui_input_probe.log"
    with open(log_path, "w", encoding="utf-8") as handle:  # noqa: ASYNC230 - 示例脚本，日志写入量极小
        handle.write(
            f" TERM={sys.platform} TERM_PROGRAM={__import__('os').environ.get('TERM_PROGRAM')} "
            f"TERM_NAME={__import__('os').environ.get('TERM')}\n"
        )

    body = Container()
    body.add_child(
        Text("input probe — 按 Ctrl+C / ↑↓←→ / Esc，屏幕会显示收到的原始序列", 1, 0)
    )
    received = Text("", 1, 0)
    body.add_child(received)
    tui.add_child(body)

    escape_count = 0

    def record(data: str) -> None:
        nonlocal escape_count
        entry = {
            "data": repr(data),
            "ctrl+c": matches_key(data, "ctrl+c"),
            "up": matches_key(data, "up"),
            "down": matches_key(data, "down"),
            "left": matches_key(data, "left"),
            "right": matches_key(data, "right"),
            "escape": matches_key(data, "escape"),
        }
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        lines.append(
            f"{entry['data']:<18} ctrl+c={entry['ctrl+c']} "
            f"↑={entry['up']} ↓={entry['down']} ←={entry['left']} →={entry['right']} esc={entry['escape']}"
        )
        received.set_text("\n".join(lines[-12:]))
        tui.request_render()
        if entry["ctrl+c"]:
            done.set()
        elif entry["escape"]:
            escape_count += 1
            if escape_count >= 2:
                done.set()

    def onKey(data: str) -> dict[str, bool] | None:
        record(data)
        return {"consume": True}

    tui.add_input_listener(onKey)

    # 非 raw 模式下 Ctrl+C 会走 SIGINT；顺手让它也能结束
    loop = asyncio.get_running_loop()
    with suppress(NotImplementedError, RuntimeError):
        loop.add_signal_handler(signal.SIGINT, done.set)

    tui.start()
    try:
        await done.wait()
    finally:
        tui.stop()
        with open(log_path, "a", encoding="utf-8") as handle:  # noqa: ASYNC230 - 示例脚本，日志写入量极小
            handle.write("--- exited ---\n")
        print(f"raw input log: {log_path}")


if __name__ == "__main__":
    asyncio.run(main())

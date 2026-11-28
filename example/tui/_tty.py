"""示例公共检查：这些 TUI demo 需要真实的 TTY stdin，否则按键根本送不进来。"""

import sys


def require_tty() -> None:
    """在管道/IDE Run 面板里直接给出明确提示，而不是画完界面后卡死。"""
    if sys.stdin.isatty():
        return
    print(
        "stdin 不是终端（TTY）。IDE 的 Run/Output 面板会把 stdin 变成管道，"
        "TUI 能渲染但收不到任何按键，所以方向键/Ctrl+C 都不会有反应。\n"
        "请在编辑器的 Terminal 面板或系统终端里运行本示例。",
        file=sys.stderr,
    )
    raise SystemExit(2)

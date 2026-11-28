"""在系统默认浏览器或文件处理程序中打开 URL/文件。"""

import subprocess
import sys
from contextlib import suppress


def open_browser(target: str) -> None:
    """按平台选择打开命令；启动失败时静默忽略。"""
    if sys.platform == "darwin":
        command, args = "open", [target]
    elif sys.platform == "win32":
        command, args = "rundll32", ["url.dll,FileProtocolHandler", target]
    else:
        command, args = "xdg-open", [target]

    with suppress(OSError):
        subprocess.Popen(
            [command, *args],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )

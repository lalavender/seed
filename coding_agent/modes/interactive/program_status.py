"""程序状态上报（OSC 7501），供终端与 agent 面板显示。"""

import base64
import os
import sys

from ...app_config import APP_NAME

PROGRAM_STATUS_ENV = f"{APP_NAME.upper()}_PROGRAM_STATUS"
PROGRAM_STATUS_STATES = (
    "working",
    "blocked",
    "done",
    "error",
    "idle",
    "clear",
)


def program_status_enabled() -> bool:
    """只在显式开启且 stdout 是终端时上报。"""
    return os.environ.get(PROGRAM_STATUS_ENV) == "1" and sys.stdout.isatty()


def format_program_status(state: str, message: str | None = None) -> str:
    """生成 OSC 7501 序列；消息只放会话名、对话框标题或错误首行。"""
    if state not in PROGRAM_STATUS_STATES:
        raise ValueError(f"Unknown program status: {state}")
    pairs = [f"state={state}", f"app={APP_NAME}"]
    if message:
        encoded = base64.b64encode(message.encode("utf-8")).decode("ascii")
        pairs.append(f"msg={encoded}")
    return "\x1b]7501;" + ":".join(pairs) + "\x1b\\"


def report_program_status(state: str, message: str | None = None) -> None:
    if not program_status_enabled():
        return
    sys.stdout.write(format_program_status(state, message))
    sys.stdout.flush()

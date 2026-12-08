"""程序恢复上报（OSC 7577）。"""

import base64
import hashlib
import os
import time
from collections.abc import Sequence

RESUME_TOKEN_ENV = "OSC7577_TOKEN"


def take_resume_token() -> str | None:
    """取出并移除恢复 token，避免子进程伪造上报。"""
    token = os.environ.pop(RESUME_TOKEN_ENV, None)
    return token or None


def format_program_resume(command: Sequence[str], token: str) -> str:
    """生成 OSC 7577 恢复序列；命令按 argv 逐项 base64 编码。"""
    timestamp = int(time.time() * 1000)
    argv = ",".join(base64.b64encode(part.encode()).decode() for part in command)
    body = f"pid={os.getpid()}:time={timestamp}:argv={argv}"
    mac = hashlib.sha256(f"{body}:{token}".encode()).hexdigest()
    return f"\x1b]7577;{body}:mac={mac}\x1b\\"


def report_program_resume(command: Sequence[str]) -> None:
    token = take_resume_token()
    if not token or not command:
        return
    import sys

    sys.stdout.write(format_program_resume(command, token))
    sys.stdout.flush()

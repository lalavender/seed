"""当前时刻的唯一取用入口：毫秒时间戳与 ISO-8601 字符串。"""

import time
from datetime import UTC, datetime


def now_ms() -> int:
    """当前 UTC 毫秒时间戳。"""
    return time.time_ns() // 1_000_000


def iso_now() -> str:
    """毫秒固定三位、以 ``Z`` 结尾的 UTC 时间。"""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")

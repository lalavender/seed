"""当前时刻的唯一取用入口：毫秒时间戳与 ISO-8601 字符串。"""

from datetime import UTC, datetime


def now_ms() -> int:
    """当前 UTC 毫秒时间戳。"""
    return int(datetime.now(UTC).timestamp() * 1000)


def iso_now() -> str:
    """毫秒固定三位、以 ``Z`` 结尾的 UTC 时间。"""
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"

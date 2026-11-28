"""HTTP 空闲超时与代理设置。"""

import math
import os
from typing import TypedDict

DEFAULT_HTTP_IDLE_TIMEOUT_MS = 300_000


class HttpIdleTimeoutChoice(TypedDict):
    """设置界面中的一个超时选项。"""

    label: str
    timeoutMs: int


HTTP_IDLE_TIMEOUT_CHOICES: list[HttpIdleTimeoutChoice] = [
    {"label": "30 sec", "timeoutMs": 30_000},
    {"label": "1 min", "timeoutMs": 60_000},
    {"label": "2 min", "timeoutMs": 120_000},
    {"label": "5 min", "timeoutMs": 300_000},
    {"label": "disabled", "timeoutMs": 0},
]


def parse_http_idle_timeout_ms(value: object) -> int | None:
    """解析用户输入的超时值；非法输入返回 ``None``，``disabled`` 返回 0。"""
    if isinstance(value, str):
        trimmed = value.strip()
        if trimmed.lower() == "disabled":
            return 0
        if len(trimmed) == 0:
            return None
        try:
            return parse_http_idle_timeout_ms(float(trimmed))
        except ValueError:
            return None

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if math.isnan(value) or value < 0:
        return None
    return int(value // 1)


def format_http_idle_timeout_ms(timeout_ms: int) -> str:
    """把毫秒值格式化为设置界面标签。"""
    for choice in HTTP_IDLE_TIMEOUT_CHOICES:
        if choice["timeoutMs"] == timeout_ms:
            return choice["label"]
    return f"{timeout_ms / 1000:g} sec"


def apply_http_proxy_settings(http_proxy: str | None) -> None:
    """把代理地址写入 ``HTTP_PROXY``/``HTTPS_PROXY``（不覆盖已有值）。"""
    proxy = http_proxy.strip() if http_proxy else ""
    if not proxy:
        return
    os.environ.setdefault("HTTP_PROXY", proxy)
    os.environ.setdefault("HTTPS_PROXY", proxy)

"""provider 重试选项转换。"""

from collections.abc import Mapping
from typing import Any

from ..utils.http import ProviderRetryOptions


def build_retry_options(
    options: Mapping[str, Any] | None,
) -> ProviderRetryOptions:
    """从请求选项提取重试配置。"""
    options = options or {}
    retry_options: ProviderRetryOptions = {}
    if (value := options.get("maxRetries")) is not None:
        retry_options["maxRetries"] = value
    if (value := options.get("maxRetryDelayMs")) is not None:
        retry_options["maxRetryDelayMs"] = value
    if (value := options.get("signal")) is not None:
        retry_options["signal"] = value
    return retry_options

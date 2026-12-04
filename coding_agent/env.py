"""coding_agent 使用的环境变量名与读取函数。

所有读取都在调用时访问 ``os.environ``，以便测试 monkeypatch 和运行时覆盖生效。
环境变量名集中在此文件；依赖应用名的 ``ENV_AGENT_DIR``/``ENV_SESSION_DIR`` 由 :mod:`coding_agent.app_config` 生成。
"""

import os

SEED_CODING_AGENT = "SEED_CODING_AGENT"
SEED_DESKTOP = "SEED_DESKTOP"
SEED_EXPERIMENTAL = "SEED_EXPERIMENTAL"
SEED_OFFLINE = "SEED_OFFLINE"
SEED_SKIP_VERSION_CHECK = "SEED_SKIP_VERSION_CHECK"
SEED_TELEMETRY = "SEED_TELEMETRY"
SEED_SHARE_VIEWER_URL = "SEED_SHARE_VIEWER_URL"
SEED_CLEAR_ON_SHRINK = "SEED_CLEAR_ON_SHRINK"
SEED_HARDWARE_CURSOR = "SEED_HARDWARE_CURSOR"
SEED_PACKAGE_DIR = "SEED_PACKAGE_DIR"

DEFAULT_SHARE_VIEWER_URL = "https://github.com/lalavender/seed/"


def is_truthy_env_flag(value: str | None) -> bool:
    """判断环境变量值是否为真（``1``/``true``/``yes``）。"""
    if not value:
        return False
    return value == "1" or value.lower() == "true" or value.lower() == "yes"


def experimental_features_enabled() -> bool:
    """实验性功能是否启用（``SEED_EXPERIMENTAL=1``）。"""
    return os.environ.get(SEED_EXPERIMENTAL) == "1"


def offline_mode_enabled() -> bool:
    """是否禁用启动网络操作。"""
    return is_truthy_env_flag(os.environ.get(SEED_OFFLINE))


def version_check_disabled() -> bool:
    """是否跳过版本检查；``SEED_SKIP_VERSION_CHECK`` 只要非空即生效。"""
    return bool(os.environ.get(SEED_SKIP_VERSION_CHECK)) or offline_mode_enabled()


def install_telemetry_override() -> str | None:
    """返回 ``SEED_TELEMETRY`` 原始值；未设置时为 ``None``。"""
    return os.environ.get(SEED_TELEMETRY)


def share_viewer_url_base() -> str:
    """返回 /share 命令的查看地址前缀。"""
    return os.environ.get(SEED_SHARE_VIEWER_URL) or DEFAULT_SHARE_VIEWER_URL


def clear_on_shrink_enabled() -> bool:
    """终端缩小时是否清除重绘残留。"""
    return os.environ.get(SEED_CLEAR_ON_SHRINK) == "1"


def hardware_cursor_enabled() -> bool:
    """是否由终端硬件光标负责定位。"""
    return os.environ.get(SEED_HARDWARE_CURSOR) == "1"

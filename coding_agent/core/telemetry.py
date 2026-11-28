"""安装遥测开关解析。"""

from typing import Protocol

from ..env import install_telemetry_override, is_truthy_env_flag


class _SettingsSource(Protocol):
    """读取用户遥测设置的最小接口。"""

    def get_enable_install_telemetry(self) -> bool: ...


def is_install_telemetry_enabled(
    settings_manager: _SettingsSource,
    telemetry_env: str | None = None,
) -> bool:
    """环境变量优先，否则读取用户设置。"""
    if telemetry_env is None:
        telemetry_env = install_telemetry_override()
    return (
        is_truthy_env_flag(telemetry_env)
        if telemetry_env is not None
        else settings_manager.get_enable_install_telemetry()
    )

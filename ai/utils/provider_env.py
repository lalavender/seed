"""provider 环境变量读取。"""

import os

from ..types import ProviderEnv

_proc_env_cache: dict[str, str] | None = None


def get_process_env() -> dict[str, str]:
    """进程环境；``os.environ`` 为空时回退到 ``/proc/self/environ``。

    上游在 Bun 编译二进制暴露空 ``process.env`` 时读取 ``/proc/self/environ``（oven-sh/bun#27802）。沙箱化 Python 进程也适用同样的回退，因此保留。
    """
    global _proc_env_cache

    if os.environ:
        return dict(os.environ)
    if _proc_env_cache is None:
        _proc_env_cache = {}
        try:
            with open("/proc/self/environ", "rb") as handle:
                data = handle.read().decode("utf-8", "surrogateescape")
        except OSError:
            return {}
        for entry in data.split("\0"):
            index = entry.find("=")
            if index > 0:
                _proc_env_cache[entry[:index]] = entry[index + 1 :]
    return dict(_proc_env_cache)


def _sandbox_env_value(name: str) -> str | None:
    """``os.environ`` 为空时的单值回退，见 :func:`get_process_env`。"""
    return None if os.environ else get_process_env().get(name)


def get_provider_env_value(name: str, env: ProviderEnv | None = None) -> str | None:
    """按 provider 作用域覆盖、进程环境、沙箱回退的顺序解析 provider env 值。"""
    return (
        (env or {}).get(name)
        or os.environ.get(name)
        or _sandbox_env_value(name)
        or None
    )

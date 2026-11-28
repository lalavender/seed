"""provider 环境变量读取。"""

import os

from ..types import ProviderEnv

_proc_env_cache: dict[str, str] | None = None


def _sandbox_env_value(name: str) -> str | None:
    """Fallback for an empty ``os.environ`` inside Linux sandboxes.

    Upstream reads ``/proc/self/environ`` when Bun compiled binaries expose an
    empty ``process.env`` (oven-sh/bun#27802). The same fallback is useful for a
    sandboxed Python process, so it is kept.
    """
    global _proc_env_cache

    if os.environ:
        return None

    if _proc_env_cache is None:
        _proc_env_cache = {}
        try:
            with open("/proc/self/environ", "rb") as handle:
                data = handle.read().decode("utf-8", "surrogateescape")
        except OSError:
            pass
        else:
            for entry in data.split("\0"):
                index = entry.find("=")
                if index > 0:
                    _proc_env_cache[entry[:index]] = entry[index + 1 :]

    return _proc_env_cache.get(name)


def get_provider_env_value(name: str, env: ProviderEnv | None = None) -> str | None:
    """Resolve a provider env value from scoped overrides, then the process env, then the sandbox fallback."""
    return (
        (env or {}).get(name)
        or os.environ.get(name)
        or _sandbox_env_value(name)
        or None
    )

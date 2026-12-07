"""默认的 provider 认证上下文."""

import os
from pathlib import Path

from .types import AuthContext


def default_provider_auth_context() -> AuthContext:
    """默认 auth context：环境变量来自进程，文件通过 ``pathlib`` 访问.

    上游动态加载 ``node:fs/promises`` 以保持浏览器安全；浏览器构建会替换此 context。
    """

    class _DefaultAuthContext(AuthContext):
        async def env(self, name: str) -> str | None:
            value = os.environ.get(name)
            return value if isinstance(value, str) and value.strip() else None

        async def file_exists(self, path: str) -> bool:
            try:
                resolved = path
                if resolved.startswith("~"):
                    resolved = str(Path.home()) + resolved[1:]
                return Path(resolved).exists()
            except OSError:
                return False

    return _DefaultAuthContext()

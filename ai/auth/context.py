"""默认的 provider 认证上下文。"""

import os
from pathlib import Path

from .types import AuthContext


def default_provider_auth_context() -> AuthContext:
    """Default auth context: env vars from the process, files via ``pathlib``.

    Upstream loads ``node:fs/promises`` dynamically to stay browser-safe; a
    browser build replaces this context instead.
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

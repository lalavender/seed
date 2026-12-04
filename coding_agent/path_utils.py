"""纯路径字符串规范化，不依赖应用配置。"""

import os
import re
from pathlib import Path
from typing import TypedDict

_UNICODE_SPACES = re.compile("[\u00a0\u2000-\u200a\u202f\u205f\u3000]")


class PathInputOptions(TypedDict, total=False):
    """``normalize_path`` / ``resolve_path`` 的可选行为开关。"""

    trim: bool
    normalizeUnicodeSpaces: bool
    stripAtPrefix: bool
    expandTilde: bool
    homeDir: str


def normalize_path(path: str, options: PathInputOptions | None = None) -> str:
    """按 ``options`` 去空白、规范化 Unicode 空格、展开 ``~`` 并解析 ``file://``。"""
    options = options or PathInputOptions()
    normalized = path.strip() if options.get("trim") else path
    if options.get("normalizeUnicodeSpaces"):
        normalized = _UNICODE_SPACES.sub(" ", normalized)
    if options.get("stripAtPrefix") and normalized.startswith("@"):
        normalized = normalized[1:]

    if options.get("expandTilde", True):
        home = options.get("homeDir")
        if home is not None:
            if normalized == "~":
                return home
            if normalized.startswith("~/") or (
                os.name == "nt" and normalized.startswith("~\\")
            ):
                return os.path.join(home, normalized[2:])
        elif normalized == "~" or normalized.startswith(("~/", "~\\")):
            normalized = os.path.expanduser(normalized)

    if normalized.startswith("file://"):
        try:
            return str(Path.from_uri(normalized))
        except ValueError:
            # 非本机或非绝对 URI 无法映射为路径，保留原值交给下游报错。
            return normalized

    return normalized

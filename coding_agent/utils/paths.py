"""路径规范化与规范化（canonicalize）辅助函数。"""

import os
import re
import sys
from pathlib import Path
from typing import TypedDict

from .child_process import spawn_process_sync

_UNICODE_SPACES = re.compile("[\u00a0\u2000-\u200a\u202f\u205f\u3000]")
_NON_LOCAL_PREFIXES: tuple[str, ...] = (
    "npm:",
    "git:",
    "github:",
    "http:",
    "https:",
    "ssh:",
)


class PathInputOptions(TypedDict, total=False):
    """``normalize_path`` / ``resolve_path`` 的可选行为开关。"""

    trim: bool
    normalizeUnicodeSpaces: bool
    stripAtPrefix: bool
    expandTilde: bool
    homeDir: str


def canonicalize_path(path: str) -> str:
    """解析符号链接；路径不存在时保留原值。"""
    return os.path.realpath(path)


def is_local_path(value: str) -> bool:
    """判断 ``value`` 是本地路径还是 npm/git/远程来源。"""
    return not value.strip().startswith(_NON_LOCAL_PREFIXES)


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


def resolve_path(
    path: str, base_dir: str | None = None, options: PathInputOptions | None = None
) -> str:
    """规范化 ``path`` 并相对 ``base_dir``（默认当前工作目录）解析为绝对路径。"""
    normalized = normalize_path(path, options)
    normalized_base_dir = normalize_path(base_dir or os.getcwd())
    return os.path.abspath(os.path.join(normalized_base_dir, normalized))


def get_cwd_relative_path(file_path: str, cwd: str) -> str | None:
    """返回 ``cwd`` 内的相对路径；在 ``cwd`` 之外时返回 ``None``。"""
    resolved_cwd = resolve_path(cwd)
    resolved_path = resolve_path(file_path, resolved_cwd)
    cwd_path = Path(resolved_cwd)
    path = Path(resolved_path)
    if not path.is_relative_to(cwd_path):
        return None
    return os.fspath(path.relative_to(cwd_path))


def format_path_relative_to_cwd_or_absolute(file_path: str, cwd: str) -> str:
    """优先返回相对 ``cwd`` 的 POSIX 风格路径，否则返回绝对路径。"""
    absolute_path = resolve_path(file_path, cwd)
    return to_posix_path(get_cwd_relative_path(absolute_path, cwd) or absolute_path)


def mark_path_ignored_by_cloud_sync(path: str) -> None:
    """标记路径，让 Dropbox/File Provider 云同步跳过它。"""
    if sys.platform == "darwin":
        for attr in ("com.dropbox.ignored", "com.apple.fileprovider.ignore#P"):
            spawn_process_sync("xattr", ["-w", attr, "1", path])
    elif sys.platform.startswith("linux"):
        spawn_process_sync(
            "setfattr", ["-n", "user.com.dropbox.ignored", "-v", "1", path]
        )


def to_posix_path(path: str | Path) -> str:
    """把路径分隔符统一为 ``/``，保留末尾分隔符。"""
    return str(path).replace(os.sep, "/")

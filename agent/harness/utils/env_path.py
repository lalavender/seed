"""与源模块内部辅助函数一致的 POSIX 风格路径工具。"""


def join_env_path(base: str, child: str) -> str:
    """拼接 POSIX 风格路径。"""
    return f"{base.rstrip('/')}/{child.lstrip('/')}"


def dirname_env_path(path: str) -> str:
    """返回 POSIX 风格父目录。"""
    normalized = path.rstrip("/")
    slash_index = normalized.rfind("/")
    return "/" if slash_index <= 0 else normalized[:slash_index]


def basename_env_path(path: str) -> str:
    """返回 POSIX 风格文件名。"""
    normalized = path.rstrip("/")
    slash_index = normalized.rfind("/")
    return normalized if slash_index == -1 else normalized[slash_index + 1 :]


def relative_env_path(root: str, path: str) -> str:
    """返回相对 root 的路径。"""
    normalized_root = root.rstrip("/")
    normalized_path = path.rstrip("/")
    if normalized_path == normalized_root:
        return ""
    if normalized_path.startswith(f"{normalized_root}/"):
        return normalized_path[len(normalized_root) + 1 :]
    return normalized_path.lstrip("/")

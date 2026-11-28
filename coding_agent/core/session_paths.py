"""应用层会话目录策略：默认目录推导与判断。"""

import re
from pathlib import Path
from typing import Protocol

from ..config import get_agent_dir, get_sessions_dir
from ..utils.paths import resolve_path


class SessionDirs(Protocol):
    """判断默认目录所需的最小会话视图。"""

    def get_cwd(self) -> str: ...
    def get_session_dir(self) -> str: ...


def get_default_session_dir_path(cwd: str, agent_dir: str | None = None) -> str:
    """返回某个 cwd 对应的默认会话目录。"""
    resolved_cwd = resolve_path(cwd)
    resolved_agent_dir = resolve_path(agent_dir or get_agent_dir())
    safe_path = (
        "--" + re.sub(r"[/\\:]", "-", re.sub(r"^[/\\]", "", resolved_cwd)) + "--"
    )
    return str(Path(resolved_agent_dir) / "sessions" / safe_path)


def get_default_session_dir(cwd: str, agent_dir: str | None = None) -> str:
    """返回并确保默认会话目录存在。"""
    session_dir = get_default_session_dir_path(cwd, agent_dir)
    Path(session_dir).mkdir(parents=True, exist_ok=True)
    return session_dir


def uses_default_session_dir(session_manager: SessionDirs) -> bool:
    """判断会话管理器是否位于当前 cwd 的默认目录。"""
    return session_manager.get_session_dir() == get_default_session_dir_path(
        session_manager.get_cwd()
    )


__all__ = [
    "get_default_session_dir",
    "get_default_session_dir_path",
    "get_sessions_dir",
    "uses_default_session_dir",
]

"""检测会话记录中的工作目录是否仍然存在。"""

import os
from typing import Protocol, TypedDict


class SessionCwdIssue(TypedDict, total=False):
    """缺失工作目录的会话信息。"""

    sessionFile: str
    sessionCwd: str
    fallbackCwd: str


class SessionCwdSource(Protocol):
    """提供当前工作目录与会话文件的来源。"""

    def get_cwd(self) -> str: ...

    def get_session_file(self) -> str | None: ...


def get_missing_session_cwd_issue(
    session_manager: SessionCwdSource,
    fallback_cwd: str,
) -> SessionCwdIssue | None:
    """返回工作目录缺失问题；目录正常或没有会话文件时返回 ``None``。"""
    session_file = session_manager.get_session_file()
    if not session_file:
        return None

    session_cwd = session_manager.get_cwd()
    if not session_cwd or os.path.exists(session_cwd):
        return None

    return SessionCwdIssue(
        sessionFile=session_file, sessionCwd=session_cwd, fallbackCwd=fallback_cwd
    )


def format_missing_session_cwd_error(issue: SessionCwdIssue) -> str:
    """格式化错误信息，包含会话文件路径。"""
    session_file = (
        f"\nSession file: {issue['sessionFile']}" if issue.get("sessionFile") else ""
    )
    return (
        f"Stored session working directory does not exist: {issue['sessionCwd']}{session_file}\n"
        f"Current working directory: {issue['fallbackCwd']}"
    )


def format_missing_session_cwd_prompt(issue: SessionCwdIssue) -> str:
    """格式化提示用户继续使用当前目录的文本。"""
    return (
        f"cwd from session file does not exist\n{issue['sessionCwd']}\n\n"
        f"continue in current cwd\n{issue['fallbackCwd']}"
    )


class MissingSessionCwdError(RuntimeError):
    """会话记录中的工作目录已不存在。"""

    def __init__(self, issue: SessionCwdIssue) -> None:
        super().__init__(format_missing_session_cwd_error(issue))
        self.name = "MissingSessionCwdError"
        self.issue = issue


def assert_session_cwd_exists(
    session_manager: SessionCwdSource, fallback_cwd: str
) -> None:
    """目录缺失时抛出 :class:`MissingSessionCwdError`。"""
    issue = get_missing_session_cwd_issue(session_manager, fallback_cwd)
    if issue:
        raise MissingSessionCwdError(issue)

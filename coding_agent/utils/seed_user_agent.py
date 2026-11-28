"""返回 seed 的 User-Agent 字符串。"""

import platform
import sys


def get_seed_user_agent(version: str) -> str:
    """生成包含版本、平台与 Python 运行时信息的 User-Agent。"""
    runtime = f"python/{platform.python_version()}"
    return f"seed/{version} ({sys.platform}; {runtime}; {platform.machine()})"

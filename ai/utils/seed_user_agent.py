"""生成 User-Agent。"""

import platform


def get_seed_user_agent() -> str:
    """生成 ``seed (<platform> <release>; <arch>)`` 形式的 User-Agent。"""
    return (
        f"seed ({platform.system().lower()} {platform.release()}; {platform.machine()})"
    )

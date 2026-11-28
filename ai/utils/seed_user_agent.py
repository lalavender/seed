"""生成 User-Agent。"""

import platform


def get_seed_user_agent() -> str:
    """``seed (<platform> <release>; <arch>)``."""
    return (
        f"seed ({platform.system().lower()} {platform.release()}; {platform.machine()})"
    )

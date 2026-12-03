"""provider 模型错误类型。"""

from typing import Any, Literal

from .diagnostics import format_thrown_value

type ModelsErrorCode = Literal[
    "model_source", "model_validation", "provider", "stream", "auth", "oauth"
]


class ModelsError(Exception):
    """模型注册表抛出的错误；携带机器可读的 ``code``。"""

    def __init__(self, code: ModelsErrorCode, message: str, cause: Any = None) -> None:
        super().__init__(_with_cause_detail(message, cause))
        self.name = "ModelsError"
        self.code = code
        self.cause = cause


def _with_cause_detail(message: str, cause: Any) -> str:
    """调用方只展示 ``error.message``，因此把底层原因保留在其中。"""
    if cause is None:
        return message
    detail = format_thrown_value(cause).strip()
    if not detail or detail in message:
        return message
    return f"{message}: {detail}"

"""provider 模型错误类型。"""

from typing import Any, Literal

from .diagnostics import format_thrown_value

type ModelsErrorCode = Literal[
    "model_source", "model_validation", "provider", "stream", "auth", "oauth"
]


class ModelsError(Exception):
    """Error raised by the model registry; carries a machine-readable ``code``."""

    def __init__(self, code: ModelsErrorCode, message: str, cause: Any = None) -> None:
        super().__init__(_with_cause_detail(message, cause))
        self.name = "ModelsError"
        self.code = code
        self.cause = cause


def _with_cause_detail(message: str, cause: Any) -> str:
    """Callers surface ``error.message`` only, so keep the underlying reason in it."""
    if cause is None:
        return message
    detail = format_thrown_value(cause).strip()
    if not detail or detail in message:
        return message
    return f"{message}: {detail}"

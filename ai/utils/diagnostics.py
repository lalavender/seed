"""assistant 诊断格式化辅助函数。"""

import time
from io import StringIO
from traceback import print_exception
from typing import Any

from ..types import AssistantMessageDiagnostic, DiagnosticErrorInfo, JsonObject


def format_thrown_value(value: Any) -> str:
    if isinstance(value, BaseException):
        return str(value) or type(value).__name__
    if isinstance(value, str):
        return value
    return str(value)


def extract_diagnostic_error(error: Any) -> DiagnosticErrorInfo:
    if not isinstance(error, BaseException):
        return {"name": "ThrownValue", "message": format_thrown_value(error)}
    code = getattr(error, "code", None)
    name = _error_name(error)
    info: DiagnosticErrorInfo = {"message": str(error) or name}
    if name:
        info["name"] = name
    stack = _error_stack(error)
    if stack:
        info["stack"] = stack
    if isinstance(code, (str, int)) and not isinstance(code, bool):
        info["code"] = code
    return info


def create_assistant_message_diagnostic(
    type: str, error: Any, details: JsonObject | None = None
) -> AssistantMessageDiagnostic:
    diagnostic: AssistantMessageDiagnostic = {
        "type": type,
        "timestamp": int(time.time() * 1000),
        "error": extract_diagnostic_error(error),
    }
    if details is not None:
        diagnostic["details"] = details
    return diagnostic


def append_assistant_message_diagnostic(
    message: Any, diagnostic: AssistantMessageDiagnostic
) -> None:
    message["diagnostics"] = [*(message.get("diagnostics") or []), diagnostic]


def _error_name(error: BaseException) -> str:
    """JS ``error.name`` — the class name unless a module sets a custom one."""
    custom = getattr(error, "errorName", None)
    return custom if isinstance(custom, str) and custom else type(error).__name__


def _error_stack(error: BaseException) -> str | None:
    if error.__traceback__ is None:
        return None
    buffer = StringIO()
    print_exception(type(error), error, error.__traceback__, limit=None, file=buffer)
    return buffer.getvalue().rstrip("\n")

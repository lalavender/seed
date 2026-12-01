"""Harness 层共享的结果与错误类型。"""

from typing import Any, Literal, NotRequired, TypedDict

from ai.types import Model

# ---------------------------------------------------------------------------
# 结果（Result）
# ---------------------------------------------------------------------------


class OkResult(TypedDict):
    ok: Literal[True]
    value: Any


class ErrResult(TypedDict):
    ok: Literal[False]
    error: Any


type Result = OkResult | ErrResult
"""可能失败的操作的结果。

可预期的失败以 ``ok=False`` 返回而不是抛出：
``{"ok": True, "value": ...}`` 或 ``{"ok": False, "error": ...}``。
``ok`` 标志判别联合类型，因此只有 ``result["ok"] is True`` 时
``result["value"]`` 才通过类型检查。
"""


def ok(value: Any = None) -> Result:
    return {"ok": True, "value": value}


def err(error: Any) -> Result:
    return {"ok": False, "error": error}


# ---------------------------------------------------------------------------
# 错误类型
# ---------------------------------------------------------------------------


class CompactionError(Exception):
    """compaction 辅助函数返回的错误。"""

    def __init__(
        self, code: str, message: str, cause: BaseException | None = None
    ) -> None:
        super().__init__(message)
        self.name = "CompactionError"
        self.code = code
        if cause is not None:
            self.__cause__ = cause


class BranchSummaryError(Exception):
    """分支摘要辅助函数返回的错误。"""

    def __init__(
        self, code: str, message: str, cause: BaseException | None = None
    ) -> None:
        super().__init__(message)
        self.name = "BranchSummaryError"
        self.code = code
        if cause is not None:
            self.__cause__ = cause


class SessionError(Exception):
    """由 session storage、repository 与 session 树操作抛出的错误。"""

    def __init__(
        self, code: str, message: str, cause: BaseException | None = None
    ) -> None:
        super().__init__(message)
        self.name = "SessionError"
        self.code = code
        if cause is not None:
            self.__cause__ = cause


class GenerateBranchSummaryOptions(TypedDict):
    """生成分支摘要的选项（harness 与 compaction 共用一个声明）。"""

    models: Any
    model: Model
    signal: NotRequired[Any]
    customInstructions: NotRequired[str | None]
    replaceInstructions: NotRequired[bool | None]
    reserveTokens: NotRequired[int]

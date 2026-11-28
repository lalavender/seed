"""Harness 层共享类型：结果、能力、会话条目与事件。"""

from typing import (
    Any,
    Literal,
    NotRequired,
    Protocol,
    Required,
    TypedDict,
    runtime_checkable,
)

from ai.types import Model

from ..utils import safe_json_stringify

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


def get_or_throw(result: Result) -> Any:
    """返回成功值，或抛出失败错误。

    面向测试与显式的适配器边界。
    """
    if result["ok"] is False:
        raise result["error"]
    return result["value"]


def get_or_undefined(result: Result) -> Any:
    """返回成功值，或 ``None``。

    类型签名只允许对象值，以避免原始值的真值判断陷阱；运行时行为不变。
    """
    if result["ok"] is True:
        return result["value"]
    return None


def to_error(error: Any) -> BaseException:
    """把未知的抛出值规整为 Exception 实例。"""
    if isinstance(error, BaseException):
        return error
    if isinstance(error, str):
        return Exception(error)
    try:
        return Exception(safe_json_stringify(error))
    except Exception:  # noqa: BLE001 - 序列化兜底
        return Exception(str(error))


# ---------------------------------------------------------------------------
# 能力声明
# ---------------------------------------------------------------------------


class Skill(TypedDict, total=False):
    """从 ``SKILL.md`` 加载或由应用提供的 skill。"""

    name: Required[str]
    description: Required[str]
    content: Required[str]
    filePath: Required[str]
    disableModelInvocation: bool


class PromptTemplate(TypedDict, total=False):
    """可格式化成 prompt 供显式调用的 prompt 模板。"""

    name: str
    description: Required[str]
    content: Required[str]


FileKind = Literal["file", "directory", "symlink"]

FileErrorCode = Literal[
    "aborted",
    "not_found",
    "permission_denied",
    "not_directory",
    "is_directory",
    "invalid",
    "not_supported",
    "unknown",
]


class FileError(Exception):
    """由 :class:`FileSystem` 文件操作返回的错误。"""

    def __init__(
        self,
        code: str,
        message: str,
        path: str | None = None,
        cause: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.name = "FileError"
        self.code = code
        self.path = path
        if cause is not None:
            self.__cause__ = cause


ExecutionErrorCode = Literal[
    "aborted",
    "timeout",
    "shell_unavailable",
    "spawn_error",
    "callback_error",
    "unknown",
]


class ExecutionError(Exception):
    """由 :meth:`ExecutionEnv.exec` 返回的错误。"""

    def __init__(
        self, code: str, message: str, cause: BaseException | None = None
    ) -> None:
        super().__init__(message)
        self.name = "ExecutionError"
        self.code = code
        if cause is not None:
            self.__cause__ = cause


CompactionErrorCode = Literal[
    "aborted", "summarization_failed", "invalid_session", "unknown"
]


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


BranchSummaryErrorCode = Literal["aborted", "summarization_failed", "invalid_session"]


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


SessionErrorCode = Literal[
    "not_found",
    "invalid_session",
    "invalid_entry",
    "invalid_fork_target",
    "storage",
    "unknown",
]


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


class FileInfo(TypedDict, total=False):
    """一个文件系统对象在 :class:`FileSystem` 中的元数据。"""

    name: Required[str]
    path: Required[str]
    kind: Required[FileKind]
    size: int
    mtimeMs: float


@runtime_checkable
class FileSystem(Protocol):
    """harness 使用的文件系统能力。

    传入方法的路径可以是绝对路径，也可以是相对 ``cwd`` 的路径。文件操作返回的
    是文件系统命名空间中的寻址路径，除非由 ``canonical_path`` 返回，否则
    不会做符号链接规范化。

    操作方法绝不能抛出或 reject。所有文件系统失败（包括意外的后端失败）都必须
    编码进返回的 :data:`Result`。实现方必须保持这一不变量。
    """

    cwd: str

    async def absolute_path(self, path: str, abort_signal: Any = None) -> Result: ...

    async def join_path(self, parts: list[str], abort_signal: Any = None) -> Result: ...

    async def read_text_file(self, path: str, abort_signal: Any = None) -> Result: ...

    async def read_text_lines(
        self, path: str, options: dict[str, Any] | None = None
    ) -> Result: ...

    async def read_binary_file(self, path: str, abort_signal: Any = None) -> Result: ...

    async def write_file(
        self, path: str, content: Any, abort_signal: Any = None
    ) -> Result: ...

    async def append_file(
        self, path: str, content: Any, abort_signal: Any = None
    ) -> Result: ...

    async def file_info(self, path: str, abort_signal: Any = None) -> Result: ...

    async def list_dir(self, path: str, abort_signal: Any = None) -> Result: ...

    async def canonical_path(self, path: str, abort_signal: Any = None) -> Result: ...

    async def exists(self, path: str, abort_signal: Any = None) -> Result: ...

    async def create_dir(
        self, path: str, options: dict[str, Any] | None = None
    ) -> Result: ...

    async def remove(
        self, path: str, options: dict[str, Any] | None = None
    ) -> Result: ...

    async def create_temp_dir(
        self, prefix: str = "tmp-", abort_signal: Any = None
    ) -> Result: ...

    async def create_temp_file(
        self, options: dict[str, Any] | None = None
    ) -> Result: ...

    async def cleanup(self) -> None: ...


class ShellExecOptions(TypedDict, total=False):
    """``Shell.exec`` 的选项。"""

    cwd: str
    env: dict[str, str]
    timeout: float
    abortSignal: Any
    onStdout: Any
    onStderr: Any


@runtime_checkable
class Shell(Protocol):
    """harness 使用的 shell 执行能力。"""

    async def exec(
        self, command: str, options: dict[str, Any] | None = None
    ) -> Result: ...

    async def cleanup(self) -> None: ...


@runtime_checkable
class ExecutionEnv(FileSystem, Shell, Protocol):
    """harness 使用的文件系统与进程执行环境。"""


class AbortResult(TypedDict, total=False):
    clearedSteer: list[Any]
    clearedFollowUp: list[Any]


class CompactResult(TypedDict, total=False):
    summary: str
    firstKeptEntryId: str
    tokensBefore: int
    details: Any


class NavigateTreeResult(TypedDict, total=False):
    cancelled: bool
    editorText: str | None
    summaryEntry: Any


class CompactionSettings(TypedDict):
    enabled: bool
    reserveTokens: int
    keepRecentTokens: int


class FileOperations(TypedDict, total=False):
    read: set[str]
    written: set[str]
    edited: set[str]


class CompactionPreparation(TypedDict):
    firstKeptEntryId: NotRequired[str]
    messagesToSummarize: list[Any]
    turnPrefixMessages: list[Any]
    isSplitTurn: bool
    tokensBefore: int
    previousSummary: NotRequired[str]
    fileOps: FileOperations
    settings: CompactionSettings


class TreePreparation(TypedDict, total=False):
    targetId: str
    oldLeafId: str | None
    commonAncestorId: str | None
    entriesToSummarize: list[Any]
    userWantsSummary: bool
    customInstructions: str
    replaceInstructions: bool
    label: str


class GenerateBranchSummaryOptions(TypedDict):
    """生成分支摘要的选项（harness 与 compaction 共用一个声明）。"""

    models: Any
    model: Model
    apiKey: NotRequired[str]
    headers: NotRequired[dict[str, str]]
    signal: NotRequired[Any]
    customInstructions: NotRequired[str | None]
    replaceInstructions: NotRequired[bool | None]
    reserveTokens: NotRequired[int]


class BranchSummaryResult(TypedDict, total=False):
    summary: str
    readFiles: list[str]
    modifiedFiles: list[str]

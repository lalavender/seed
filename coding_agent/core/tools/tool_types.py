"""内置工具与扩展工具共享的类型定义。"""

from collections.abc import Awaitable, Callable
from typing import Any, TypedDict

from agent.harness.utils.truncate import TruncationResult
from agent.types import ToolExecutionMode


class Edit(TypedDict):
    oldText: str
    newText: str


class BashToolInput(TypedDict, total=False):
    command: str
    timeout: int


class BashToolDetails(TypedDict, total=False):
    truncation: TruncationResult
    fullOutputPath: str


class BashOperations(TypedDict, total=False):
    """Pluggable operations for the bash tool (override for remote execution)."""

    exec: Any


class EditToolInput(TypedDict, total=False):
    path: str
    edits: list[Edit]


class EditToolDetails(TypedDict, total=False):
    diff: str
    patch: str
    firstChangedLine: int


class FindToolInput(TypedDict, total=False):
    pattern: str
    path: str
    limit: int


class FindToolDetails(TypedDict, total=False):
    truncation: TruncationResult
    resultLimitReached: int


class GrepToolInput(TypedDict, total=False):
    pattern: str
    path: str
    glob: str
    ignore_case: bool
    literal: bool
    context: int
    limit: int


class GrepToolDetails(TypedDict, total=False):
    truncation: TruncationResult
    matchLimitReached: int
    linesTruncated: bool


class LsToolInput(TypedDict, total=False):
    path: str
    limit: int


class LsToolDetails(TypedDict, total=False):
    truncation: TruncationResult
    entryLimitReached: int


class ReadToolInput(TypedDict, total=False):
    path: str
    offset: int
    limit: int


class ReadToolDetails(TypedDict, total=False):
    truncation: TruncationResult


class WriteToolInput(TypedDict, total=False):
    path: str
    content: str


class ToolRenderResultOptions(TypedDict):
    """工具结果的渲染选项。"""

    expanded: bool
    """结果视图是否展开。"""

    isPartial: bool
    """是否为部分/流式结果。"""


class ToolRenderContext(TypedDict, total=False):
    """传递给工具渲染器的上下文。"""

    args: Any
    """当前工具调用参数。同一工具调用的调用/结果渲染共享。"""

    toolCallId: str
    """本次工具执行的唯一 id。同一工具调用的调用/结果渲染保持稳定。"""

    invalidate: Callable[[], None]
    """使该工具执行组件失效以重绘。"""

    lastComponent: Any
    """该渲染槽位之前返回的组件（如果有）。"""

    state: Any
    """该工具行的共享渲染器状态。由 tool_execution.py 初始化。"""

    cwd: str
    """本次工具执行的工作目录。"""

    executionStarted: bool
    """工具执行是否已开始。"""

    argsComplete: bool
    """工具调用参数是否完整。"""

    isPartial: bool
    """工具结果是否为部分/流式。"""

    expanded: bool
    """结果视图是否展开。"""

    showImages: bool
    """TUI 中当前是否显示内联图片。"""

    isError: bool
    """当前结果是否为错误。"""


class ToolDefinition(TypedDict, total=False):
    """``registerTool()`` 使用的工具定义（运行时是普通 dict）。

    ``parameters`` 是 JSON Schema 字典（上游为 TypeBox ``TSchema``）。
    """

    name: str
    """工具名称（用于 LLM 工具调用）。"""

    label: str
    """UI 中的人类可读标签。"""

    description: str
    """给 LLM 的描述。"""

    promptSnippet: str | None
    """可选的一行摘要，用于默认系统提示的 Available tools 部分。"""

    promptGuidelines: list[str] | None
    """可选的指南要点，追加到默认系统提示的 Guidelines 部分。"""

    parameters: Any
    """参数模式（JSON Schema）。"""

    renderShell: str | None
    """``"default" | "self"`` - ToolExecutionComponent 是否渲染标准彩色外壳。"""

    prepareArguments: Callable[[Any], Any] | None
    """兼容层，在 schema 验证前准备原始工具调用参数。"""

    executionMode: ToolExecutionMode | None
    """每工具执行模式覆盖（``"sequential"`` / ``"parallel"``）。"""

    execute: Callable[..., Awaitable[Any]]
    """执行工具：``execute(toolCallId, params, signal, onUpdate, ctx)``。"""

    renderCall: Callable[..., Any] | None
    """工具调用显示的自定义渲染：``renderCall(args, theme, context)``。"""

    renderResult: Callable[..., Any] | None
    """工具结果显示的自定义渲染：``renderResult(result, options, theme, context)``。"""

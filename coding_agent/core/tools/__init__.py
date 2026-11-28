"""coding-agent 的工具注册表。

导出所有工具工厂，以及 coding、read-only、all 三组工具。
"""

from collections.abc import Callable
from typing import Literal, TypedDict

from agent.types import AgentTool
from coding_agent.core.extensions.types import ToolDefinition

from .bash import (
    BashOperations,
    BashSpawnContext,
    BashSpawnHook,
    BashToolDetails,
    BashToolInput,
    BashToolOptions,
    create_bash_tool,
    create_bash_tool_definition,
    create_local_bash_operations,
)
from .edit import (
    EditOperations,
    EditToolDetails,
    EditToolInput,
    EditToolOptions,
    create_edit_tool,
    create_edit_tool_definition,
)
from .file_mutation_queue import with_file_mutation_queue
from .find import (
    FindOperations,
    FindToolDetails,
    FindToolInput,
    FindToolOptions,
    create_find_tool,
    create_find_tool_definition,
)
from .grep import (
    GrepOperations,
    GrepToolDetails,
    GrepToolInput,
    GrepToolOptions,
    create_grep_tool,
    create_grep_tool_definition,
)
from .ls import (
    LsOperations,
    LsToolDetails,
    LsToolInput,
    LsToolOptions,
    create_ls_tool,
    create_ls_tool_definition,
)
from .read import (
    ReadOperations,
    ReadToolDetails,
    ReadToolInput,
    ReadToolOptions,
    create_read_tool,
    create_read_tool_definition,
)
from .truncate import (
    DEFAULT_MAX_BYTES,
    DEFAULT_MAX_LINES,
    TruncationOptions,
    TruncationResult,
    format_size,
    truncate_head,
    truncate_line,
    truncate_tail,
)
from .write import (
    WriteOperations,
    WriteToolInput,
    WriteToolOptions,
    create_write_tool,
    create_write_tool_definition,
)

Tool = AgentTool
ToolDef = ToolDefinition
ToolName = Literal["read", "bash", "edit", "write", "grep", "find", "ls"]

_CODING_TOOL_NAMES: tuple[ToolName, ...] = ("read", "bash", "edit", "write")
_READ_ONLY_TOOL_NAMES: tuple[ToolName, ...] = ("read", "grep", "find", "ls")
_ALL_TOOL_NAMES: tuple[ToolName, ...] = (
    "read",
    "bash",
    "edit",
    "write",
    "grep",
    "find",
    "ls",
)

ALL_TOOL_NAMES: set[ToolName] = set(_ALL_TOOL_NAMES)


class ToolsOptions(TypedDict, total=False):
    """按工具名分组的选项。"""

    read: ReadToolOptions
    bash: BashToolOptions
    write: WriteToolOptions
    edit: EditToolOptions
    grep: GrepToolOptions
    find: FindToolOptions
    ls: LsToolOptions


ToolDefinitionFactory = Callable[[str, ToolsOptions], ToolDef]
ToolFactory = Callable[[str, ToolsOptions], Tool]

_TOOL_DEFINITION_FACTORIES: dict[ToolName, ToolDefinitionFactory] = {
    "read": lambda cwd, options: create_read_tool_definition(cwd, options.get("read")),
    "bash": lambda cwd, options: create_bash_tool_definition(cwd, options.get("bash")),
    "edit": lambda cwd, options: create_edit_tool_definition(cwd, options.get("edit")),
    "write": lambda cwd, options: create_write_tool_definition(
        cwd, options.get("write")
    ),
    "grep": lambda cwd, options: create_grep_tool_definition(cwd, options.get("grep")),
    "find": lambda cwd, options: create_find_tool_definition(cwd, options.get("find")),
    "ls": lambda cwd, options: create_ls_tool_definition(cwd, options.get("ls")),
}

_TOOL_FACTORIES: dict[ToolName, ToolFactory] = {
    "read": lambda cwd, options: create_read_tool(cwd, options.get("read")),
    "bash": lambda cwd, options: create_bash_tool(cwd, options.get("bash")),
    "edit": lambda cwd, options: create_edit_tool(cwd, options.get("edit")),
    "write": lambda cwd, options: create_write_tool(cwd, options.get("write")),
    "grep": lambda cwd, options: create_grep_tool(cwd, options.get("grep")),
    "find": lambda cwd, options: create_find_tool(cwd, options.get("find")),
    "ls": lambda cwd, options: create_ls_tool(cwd, options.get("ls")),
}


def create_tool_definition(
    tool_name: ToolName, cwd: str, options: ToolsOptions | None = None
) -> ToolDef:
    """创建指定名称的工具定义。"""
    return _TOOL_DEFINITION_FACTORIES[tool_name](cwd, options or {})


def create_tool(
    tool_name: ToolName, cwd: str, options: ToolsOptions | None = None
) -> Tool:
    """创建指定名称的 ``AgentTool``。"""
    return _TOOL_FACTORIES[tool_name](cwd, options or {})


def create_coding_tool_definitions(
    cwd: str, options: ToolsOptions | None = None
) -> list[ToolDef]:
    """创建编码工具组（read、bash、edit、write）的定义。"""
    return [
        _TOOL_DEFINITION_FACTORIES[name](cwd, options or {})
        for name in _CODING_TOOL_NAMES
    ]


def create_read_only_tool_definitions(
    cwd: str, options: ToolsOptions | None = None
) -> list[ToolDef]:
    """创建只读工具组（read、grep、find、ls）的定义。"""
    return [
        _TOOL_DEFINITION_FACTORIES[name](cwd, options or {})
        for name in _READ_ONLY_TOOL_NAMES
    ]


def create_all_tool_definitions(
    cwd: str, options: ToolsOptions | None = None
) -> dict[str, ToolDef]:
    """创建全部内置工具的定义。"""
    return {
        name: _TOOL_DEFINITION_FACTORIES[name](cwd, options or {})
        for name in _ALL_TOOL_NAMES
    }


def create_coding_tools(cwd: str, options: ToolsOptions | None = None) -> list[Tool]:
    """创建编码工具组（read、bash、edit、write）。"""
    return [_TOOL_FACTORIES[name](cwd, options or {}) for name in _CODING_TOOL_NAMES]


def create_read_only_tools(cwd: str, options: ToolsOptions | None = None) -> list[Tool]:
    """创建只读工具组（read、grep、find、ls）。"""
    return [_TOOL_FACTORIES[name](cwd, options or {}) for name in _READ_ONLY_TOOL_NAMES]


def create_all_tools(
    cwd: str, options: ToolsOptions | None = None
) -> dict[ToolName, Tool]:
    """创建全部内置工具。"""
    return {name: _TOOL_FACTORIES[name](cwd, options or {}) for name in _ALL_TOOL_NAMES}


__all__ = [
    "DEFAULT_MAX_BYTES",
    "DEFAULT_MAX_LINES",
    "BashOperations",
    "BashSpawnContext",
    "BashSpawnHook",
    "BashToolDetails",
    "BashToolInput",
    "BashToolOptions",
    "EditOperations",
    "EditToolDetails",
    "EditToolInput",
    "EditToolOptions",
    "FindOperations",
    "FindToolDetails",
    "FindToolInput",
    "FindToolOptions",
    "GrepOperations",
    "GrepToolDetails",
    "GrepToolInput",
    "GrepToolOptions",
    "LsOperations",
    "LsToolDetails",
    "LsToolInput",
    "LsToolOptions",
    "ReadOperations",
    "ReadToolDetails",
    "ReadToolInput",
    "ReadToolOptions",
    "Tool",
    "ToolDef",
    "ToolDefinitionFactory",
    "ToolFactory",
    "ToolName",
    "ToolsOptions",
    "TruncationOptions",
    "TruncationResult",
    "WriteOperations",
    "WriteToolInput",
    "WriteToolOptions",
    "ALL_TOOL_NAMES",
    "create_all_tool_definitions",
    "create_all_tools",
    "create_bash_tool",
    "create_bash_tool_definition",
    "create_coding_tool_definitions",
    "create_coding_tools",
    "create_edit_tool",
    "create_edit_tool_definition",
    "create_find_tool",
    "create_find_tool_definition",
    "create_grep_tool",
    "create_grep_tool_definition",
    "create_local_bash_operations",
    "create_ls_tool",
    "create_ls_tool_definition",
    "create_read_only_tool_definitions",
    "create_read_only_tools",
    "create_read_tool",
    "create_read_tool_definition",
    "create_tool",
    "create_tool_definition",
    "create_write_tool",
    "create_write_tool_definition",
    "format_size",
    "truncate_head",
    "truncate_line",
    "truncate_tail",
    "with_file_mutation_queue",
]

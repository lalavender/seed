"""coding-agent 的工具注册表。

导出全部内置工具的定义与 ``AgentTool`` 工厂。
"""

from collections.abc import Callable
from typing import Literal, TypedDict

from agent.types import AgentTool
from coding_agent.core.tools.tool_types import ToolDefinition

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
from .support.truncate import (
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

_ALL_TOOL_NAMES: tuple[ToolName, ...] = (
    "read",
    "bash",
    "edit",
    "write",
    "grep",
    "find",
    "ls",
)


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


def create_all_tool_definitions(
    cwd: str, options: ToolsOptions | None = None
) -> dict[str, ToolDef]:
    """创建全部内置工具的定义。"""
    return {
        name: _TOOL_DEFINITION_FACTORIES[name](cwd, options or {})
        for name in _ALL_TOOL_NAMES
    }


def create_all_tools(
    cwd: str, options: ToolsOptions | None = None
) -> dict[ToolName, Tool]:
    """创建全部内置工具，供测试与集成用例直接执行。"""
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
    "create_all_tool_definitions",
    "create_all_tools",
    "create_bash_tool",
    "create_bash_tool_definition",
    "create_edit_tool",
    "create_edit_tool_definition",
    "create_find_tool",
    "create_find_tool_definition",
    "create_grep_tool",
    "create_grep_tool_definition",
    "create_local_bash_operations",
    "create_ls_tool",
    "create_ls_tool_definition",
    "create_read_tool",
    "create_read_tool_definition",
    "create_write_tool",
    "create_write_tool_definition",
    "format_size",
    "truncate_head",
    "truncate_line",
    "truncate_tail",
    "with_file_mutation_queue",
]

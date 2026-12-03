"""在扩展 ``ToolDefinition`` 与 agent ``AgentTool`` 之间转换。"""

from collections.abc import Callable
from typing import cast

from agent.abort import AbortSignal
from agent.types import (
    AgentTool,
    AgentToolDefinition,
    AgentToolResult,
    AgentToolUpdateCallback,
)
from coding_agent.core.extensions.types import ExtensionContext, ToolDefinition


def wrap_tool_definition(
    definition: ToolDefinition,
    ctx_factory: Callable[[], ExtensionContext] | None = None,
) -> AgentToolDefinition:
    """把扩展工具定义包装成核心运行时使用的 ``AgentTool``。"""

    async def execute(
        tool_call_id: str,
        params: object,
        signal: AbortSignal | None = None,
        on_update: AgentToolUpdateCallback | None = None,
    ) -> AgentToolResult:
        return cast(
            "AgentToolResult",
            await definition["execute"](
                tool_call_id,
                params,
                signal,
                on_update,
                ctx_factory() if ctx_factory is not None else None,
            ),
        )

    return AgentToolDefinition(
        name=definition["name"],
        description=definition["description"],
        parameters=definition["parameters"],
        label=definition["label"],
        execute=execute,
        prepare_arguments=definition.get("prepareArguments"),
        execution_mode=definition.get("executionMode"),
    )


def wrap_tool_definitions(
    definitions: list[ToolDefinition],
    ctx_factory: Callable[[], ExtensionContext] | None = None,
) -> list[AgentToolDefinition]:
    """批量包装工具定义。"""
    return [wrap_tool_definition(definition, ctx_factory) for definition in definitions]


def create_tool_definition_from_agent_tool(tool: AgentTool) -> ToolDefinition:
    """从 ``AgentTool`` 合成最小可用的 ``ToolDefinition``。"""

    async def execute(
        tool_call_id: str,
        params: object,
        signal: AbortSignal | None = None,
        on_update: AgentToolUpdateCallback | None = None,
    ) -> AgentToolResult:
        return await tool.execute(tool_call_id, params, signal, on_update)

    return ToolDefinition(
        name=tool.name,
        label=tool.label,
        description=tool.description,
        parameters=tool.parameters,
        prepareArguments=getattr(tool, "prepare_arguments", None),
        executionMode=getattr(tool, "execution_mode", None),
        execute=execute,
    )

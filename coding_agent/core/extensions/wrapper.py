"""扩展注册工具的工具包装器。

这些包装器仅适配工具执行，使扩展工具能接收到 runner 上下文。
工具调用与工具结果的拦截由 AgentSession 通过 agent-core 钩子处理。
"""

from typing import TYPE_CHECKING

from agent.types import AgentToolDefinition

from ..tools.tool_definition_wrapper import wrap_tool_definition, wrap_tool_definitions

if TYPE_CHECKING:
    from .runner import ExtensionRunner
    from .types import RegisteredTool


def wrap_registered_tool(
    registered_tool: RegisteredTool, runner: ExtensionRunner
) -> AgentToolDefinition:
    """将 RegisteredTool 包装为 AgentTool。

    使用 runner 的 ``createContext()``，保证工具与事件处理器之间上下文一致。
    """
    return wrap_tool_definition(
        registered_tool["definition"], lambda: runner.create_context()
    )


def wrap_registered_tools(
    registered_tools: list[RegisteredTool], runner: ExtensionRunner
) -> list[AgentToolDefinition]:
    """将所有注册工具包装为 AgentTool。

    使用 runner 的 ``createContext()``，保证工具与事件处理器之间上下文一致。
    """
    return wrap_tool_definitions(
        [registered_tool["definition"] for registered_tool in registered_tools],
        lambda: runner.create_context(),
    )

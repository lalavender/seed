"""Anthropic Messages API 共享常量与选项类型."""

from typing import Any, Literal, NotRequired, TypedDict

from ...types import StreamOptions

type AnthropicEffort = Literal["low", "medium", "high", "xhigh", "max"]
type AnthropicThinkingDisplay = Literal["summarized", "omitted"]

FINE_GRAINED_TOOL_STREAMING_BETA = "fine-grained-tool-streaming-2025-05-14"
INTERLEAVED_THINKING_BETA = "interleaved-thinking-2025-05-14"
SERVER_SIDE_FALLBACK_BETA = "server-side-fallback-2026-07-01"
MID_CONVERSATION_OUTPUT_CONFIG_BETA = "mid-conversation-output-config-2026-07-01"
THINKING_BINDING_CONTROLS_BETA = "thinking-binding-controls-2026-08-01"
INLINE_TOOLS_BETA = "inline-tools-2026-09-15"
MESSAGE_THREADS_BETA = "message-threads-2026-08-12"

#: 使用原生工具变更时声明的稳定 deferred tool 占位符。
#:
#: Anthropic 会为会话中途的工具变更添加隐藏的 prompt 脚手架；
#: 从第一次请求就声明该占位符，可让脚手架保留在
#: 缓存前缀中，因此第一次工具变更不会使缓存失效。
DEFERRED_TOOL_PLACEHOLDER: dict[str, Any] = {
    "name": "__pi_deferred_placeholder__",
    "description": "Reserved placeholder. Never available. Never call this.",
    "input_schema": {"type": "object", "properties": {}, "required": []},
    "defer_loading": True,
}

# 隐身模式：完全模仿 Claude Code 的工具命名。
claude_code_version = "2.1.322"
claude_code_tools = [
    "Read",
    "Write",
    "Edit",
    "Bash",
    "Grep",
    "Glob",
    "AskUserQuestion",
    "EnterPlanMode",
    "ExitPlanMode",
    "KillShell",
    "NotebookEdit",
    "Skill",
    "Task",
    "TaskOutput",
    "TodoWrite",
    "WebFetch",
    "WebSearch",
]
cc_tool_lookup = {name.lower(): name for name in claude_code_tools}


class AnthropicOptions(StreamOptions, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    thinkingEnabled: bool
    thinkingBudgetTokens: int
    effort: AnthropicEffort
    thinkingDisplay: AnthropicThinkingDisplay
    interleavedThinking: bool
    toolChoice: str | dict[str, Any]
    client: Any


class AnthropicCompatResolved(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    supportsEagerToolInputStreaming: bool
    supportsLongCacheRetention: bool
    sendSessionAffinityHeaders: bool
    sessionAffinityFormat: NotRequired[
        Literal["openai", "openai-nosession", "openrouter"]
    ]
    supportsCacheControlOnTools: bool
    supportsTemperature: bool
    allowEmptySignature: bool
    supportsStrictTools: bool
    supportsMidConvoSystemMessages: bool
    supportsMidConvoToolChanges: bool
    supportsMessageThreads: bool

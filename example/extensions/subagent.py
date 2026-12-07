"""``subagent`` 扩展：把自包含任务委派给在全新上下文中运行的子 agent。

安装：把本文件放入项目的 ``.seed/extensions/`` 或全局
``~/.seed/agent/extensions/``，也可以用 ``seed -e <path>`` 临时加载。

注册的工具 ``subagent``：

- ``prompt``（必填）：子 agent 能看到的全部任务说明。子 agent 看不到主对话，
  所以 ``prompt`` 必须自包含：目标、相关路径、约束和期望结果。
- ``description``（可选）：给用户看的简短说明。

子 agent 默认使用 ``read``、``bash``、``edit``、``write``，与主 agent 默认激活
的工具一致。它只把最后一条 assistant 文本交回主 agent；没有文本视为失败。

每个子 agent 都是一条真实的 seed 会话：父会话有会话文件时，子会话落在同一个
session 目录，头部的 ``parentSession`` 指向父会话文件、``parentSessionKind`` 为
``subagent``（fork 分支不写 kind，两者据此区分），会话名是任务描述；父会话只有
内存时，子会话也用 ``SessionManager.in_memory()``。子会话 id 就是子 agent id，
live 事件与历史回看因此共用一个标识。每次调用只使用局部状态，同一批工具调用
可以并行运行。
"""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any, TypedDict

from agent.abort import AbortSignal
from agent.harness.session import SessionManager
from ai.types import Model
from coding_agent.core.extensions.types import (
    ExtensionAPI,
    ExtensionContext,
    ToolDefinition,
)
from coding_agent.core.resources import DefaultResourceLoader
from coding_agent.core.session import create_agent_session
from coding_agent.core.settings import SettingsManager

SUBAGENT_TOOL_NAME = "subagent"
SUBAGENT_CUSTOM_TYPE = "subagent"
#: 子会话头部的 ``parentSessionKind`` 取值；宿主只把它当非空字符串，不解释具体值。
SUBAGENT_SESSION_KIND = "subagent"
SUBAGENT_TOOLS = ("read", "bash", "edit", "write")
#: 转发给客户端的子会话事件类型；agent/turn/queue 事件由信封 status 取代。
SUBAGENT_FORWARDED_EVENTS = frozenset(
    {
        "message_start",
        "message_update",
        "message_end",
        "tool_execution_start",
        "tool_execution_update",
        "tool_execution_end",
    }
)
SUBAGENT_SYSTEM_PROMPT = (
    "You are a subagent delegated by the main agent. You see only this task, "
    "not the main conversation. Collect everything you need with the available "
    "tools. Your final message is the entire result the main agent receives: "
    "report concrete findings or changes, not a narration of your steps, and "
    "never ask the main agent a question."
)


class SubagentRequest(TypedDict):
    """一次委派的参数，已通过边界校验。"""

    prompt: str
    description: str | None


def extension(api: ExtensionAPI) -> None:
    """注册 ``subagent`` 工具。"""
    api.registerTool(_subagent_tool_definition(execute_subagent))


def _subagent_tool_definition(
    execute: Callable[..., Awaitable[dict[str, object]]],
) -> ToolDefinition:
    return {
        "name": SUBAGENT_TOOL_NAME,
        "label": "Subagent",
        "description": (
            "Delegate a self-contained task to a subagent that runs with a fresh "
            "context. The subagent cannot see this conversation, so the prompt "
            "must contain every instruction, path, and constraint it needs. It "
            "returns only its final message text."
        ),
        "promptSnippet": "Delegate a self-contained task to a subagent",
        "promptGuidelines": [
            "Use the subagent tool for self-contained research or implementation "
            "work whose intermediate output should not fill this conversation.",
            "Write the subagent prompt as a complete brief: goal, files, "
            "constraints, and the expected result. The subagent cannot see this "
            "conversation and cannot ask follow-up questions.",
            "The subagent returns only its final text; verify anything that "
            "matters before relying on it.",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": (
                        "Complete task brief for the subagent: what to do, where, "
                        "and what result to return."
                    ),
                },
                "description": {
                    "type": "string",
                    "description": "Short label for this delegation, shown to the user.",
                },
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
        "execute": execute,
    }


async def execute_subagent(
    _tool_call_id: str,
    params: object,
    signal: AbortSignal | None,
    _on_update: object,
    ctx: ExtensionContext,
) -> dict[str, object]:
    """校验参数、运行子 agent，并把它的最终文本包装成工具结果。"""
    request, error = _read_subagent_request(params)
    if request is None:
        return _tool_result(error, is_error=True)
    text, failed = await _run_subagent(request, ctx, signal)
    return _tool_result(text, is_error=failed)


async def _run_subagent(
    request: SubagentRequest, ctx: ExtensionContext, signal: AbortSignal | None
) -> tuple[str, bool]:
    """在独立子会话中运行子 agent，返回 ``(最终文本, 是否失败)``。

    父会话的 abort 会转发给子会话；子会话自己的中止状态不传回父会话。
    子会话的全部事件通过 ``ctx.ui.emitCustomEvent`` 原样转发，不写入父会话消息。
    """
    model = ctx.model
    description = _subagent_description(request)
    try:
        manager = _create_child_session_manager(ctx, description)
    except Exception as error:  # noqa: BLE001 - 创建失败经 live 事件与工具结果上报
        error_text = f"子agent执行失败：{error}"
        # 没有真实会话 id 时生成一个：客户端按 id 建卡片，空 id 会被拒绝。
        _emit_failed(ctx, f"sub-{uuid.uuid4()}", error_text)
        return error_text, True

    subagent_id = manager.get_session_id()
    session_path = manager.get_session_file()
    start: dict[str, object] = {
        "id": subagent_id,
        "description": description,
        "status": "running",
        "sessionPath": session_path,
    }
    # 子 agent 继承父会话模型；把模型随开始事件带给客户端显示。
    if model is not None:
        start["model"] = _model_payload(model)
    ctx.ui.emitCustomEvent(SUBAGENT_CUSTOM_TYPE, start)

    if model is None:
        error_text = "没有可用模型，无法运行子 agent。"
        _emit_failed(ctx, subagent_id, error_text)
        return error_text, True

    settings = SettingsManager.in_memory()
    session = None
    # 保存同一个绑定方法对象：remove_event_listener 按对象身份移除，
    # 每次访问 session.agent.abort 都会生成新的绑定方法。
    child_abort = None
    unsubscribe = None
    text = ""
    failure = ""

    def forward(event: dict[str, Any]) -> None:
        """把子会话的转录与工具事件原样转发，其余事件由信封 status 表达。"""
        if event.get("type") not in SUBAGENT_FORWARDED_EVENTS:
            return
        ctx.ui.emitCustomEvent(
            SUBAGENT_CUSTOM_TYPE,
            {"id": subagent_id, "status": "running", "event": event},
        )

    try:
        loader = DefaultResourceLoader(
            {
                "cwd": ctx.cwd,
                "settingsManager": settings,
                "noExtensions": True,
                "noSkills": True,
                "noPromptTemplates": True,
                "noThemes": True,
                "noContextFiles": True,
                "systemPrompt": SUBAGENT_SYSTEM_PROMPT,
            }
        )
        await loader.reload()
        result = await create_agent_session(
            {
                "cwd": ctx.cwd,
                "model": model,
                "modelRegistry": ctx.modelRegistry,
                "settingsManager": settings,
                "resourceLoader": loader,
                "sessionManager": manager,
                "tools": list(SUBAGENT_TOOLS),
            }
        )
        session = result["session"]
        unsubscribe = session.subscribe(forward)
        if signal is not None:
            child_abort = session.agent.abort
            signal.add_event_listener("abort", child_abort)
        # 关掉模板展开：任务文本以 "/" 开头时不得被当成命令或模板。
        await session.prompt(
            _task_prompt(ctx.cwd, request["prompt"]),
            {"expandPromptTemplates": False},
        )
        text = _last_assistant_text(session.state.messages)
    except Exception as error:  # noqa: BLE001 - 子 agent 失败作为工具结果返回
        failure = f"子agent执行失败：{error}"
    finally:
        # 先退订再释放：dispose 期间的事件不再冒充运行中的子会话事件。
        if unsubscribe is not None:
            unsubscribe()
        if signal is not None and child_abort is not None:
            signal.remove_event_listener("abort", child_abort)
        if session is not None:
            session.dispose()

    if failure:
        _emit_failed(ctx, subagent_id, failure)
        return failure, True
    if not text.strip():
        failure = "子 agent 没有返回最终文本，委派失败。"
        _emit_failed(ctx, subagent_id, failure)
        return failure, True
    ctx.ui.emitCustomEvent(
        SUBAGENT_CUSTOM_TYPE,
        {"id": subagent_id, "status": "completed", "sessionPath": session_path},
    )
    return text, False


def _create_child_session_manager(
    ctx: ExtensionContext, description: str
) -> SessionManager:
    """创建子会话管理器：父会话有文件时落盘到同一目录，否则只保留内存会话。"""
    parent_file = ctx.sessionManager.get_session_file()
    if parent_file is None:
        return SessionManager.in_memory()
    manager = SessionManager.create(
        ctx.cwd,
        ctx.sessionManager.get_session_dir(),
        {
            "parentSession": parent_file,
            "parentSessionKind": SUBAGENT_SESSION_KIND,
        },
    )
    manager.append_session_info(description)
    return manager


def _model_payload(model: Model[Any]) -> dict[str, str]:
    """live 事件里的模型标识；名字缺失时用 id。"""
    return {
        "provider": model["provider"],
        "id": model["id"],
        "name": model["name"] or model["id"],
    }


def _subagent_description(request: SubagentRequest) -> str:
    """取用户给的描述；为空时退回 prompt 第一行，截断到 80 字符。"""
    description = request["description"]
    if description is not None and description.strip():
        return description
    return request["prompt"].strip().splitlines()[0][:80]


def _emit_failed(ctx: ExtensionContext, subagent_id: str, text: str) -> None:
    """发送失败事件；错误只放在 ``error`` 字段，不伪造 message 事件。"""
    ctx.ui.emitCustomEvent(
        SUBAGENT_CUSTOM_TYPE,
        {"id": subagent_id, "status": "failed", "error": text},
    )


def _task_prompt(cwd: str, prompt: str) -> str:
    """子 agent 的 user prompt：先给工作目录，空行后原样放任务。"""
    return f"Working directory: {cwd}\n\n{prompt}"


def _content_text(content: object) -> str:
    """拼接消息或工具结果内容里的文本块。"""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        block.get("text", "")
        for block in content
        if isinstance(block, dict) and block.get("type") == "text"
    )


def _last_assistant_text(messages: list[dict[str, object]]) -> str:
    """返回最后一条 assistant 消息的文本；没有则返回空字符串。"""
    for message in reversed(messages):
        if message.get("role") != "assistant":
            continue
        return _content_text(message.get("content"))
    return ""


def _tool_result(text: str, is_error: bool = False) -> dict[str, object]:
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


def _read_subagent_request(params: object) -> tuple[SubagentRequest | None, str]:
    """校验工具参数。

    ``params`` 是模型给的 JSON，属于信任边界，必须逐项检查。返回
    ``(请求, 错误)``：成功时错误为空字符串，失败时请求为 ``None``。
    """
    if not isinstance(params, dict):
        return None, "subagent 的参数必须是对象。"
    prompt = params.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return None, "subagent 需要非空的 prompt 字符串。"
    description: str | None = None
    if "description" in params:
        value = params["description"]
        if not isinstance(value, str):
            return None, "subagent 的 description 必须是字符串。"
        description = value
    return SubagentRequest(prompt=prompt, description=description), ""

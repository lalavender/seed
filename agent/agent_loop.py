"""低层 agent 循环：流式消息、工具执行与排队消息。"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Literal, TypedDict, cast

# 默认入口使用内置 provider 集合的 Models 分派；coding_agent 注入自己的 streamFn
# 以接入 AuthStorage、超时与重试设置。
from ai.providers.all import builtin_models
from ai.types import (
    AssistantMessage,
    AssistantMessageEventStream,
    Context,
    Model,
    SimpleStreamOptions,
    ToolResultMessage,
)
from ai.utils.event_stream import EventStream
from ai.utils.validation import validate_tool_arguments

from .types import (
    AgentContext,
    AgentEvent,
    AgentLoopConfig,
    AgentMessage,
    AgentTool,
    AgentToolCall,
    AgentToolResult,
    ShouldStopAfterTurnContext,
    StreamFn,
)
from .utils import maybe_await, now_ms, spawn


def default_stream_fn(
    model: Model,
    context: Context,
    options: SimpleStreamOptions | None = None,
) -> AssistantMessageEventStream:
    """未注入 ``streamFn`` 时的默认入口：内置 provider 上按模型 api 分派。

    每次调用新建一个 ``Models`` 集合（约 0.1ms），使用环境变量凭据；
    应用层应注入自己的 ``streamFn`` 以接入凭据存储。
    """
    return builtin_models().stream_simple(model, context, options)


class ExecutedToolBatch(TypedDict):
    """一批工具调用产生的 tool-result 消息，以及循环是否应当停止。"""

    messages: list[ToolResultMessage]
    terminate: bool


class ToolCallExecution(TypedDict):
    """调用工具 ``execute`` 处理器的结果。"""

    result: AgentToolResult
    isError: bool


class FinalizedToolCall(TypedDict):
    """一次工具调用及其最终结果（已经过 ``afterToolCall``）。"""

    toolCall: AgentToolCall
    result: AgentToolResult
    isError: bool


class ImmediateToolCallPreparation(TypedDict):
    """该调用无法执行（被拦截、已中止、工具未知或参数不合法）。"""

    kind: Literal["immediate"]
    result: AgentToolResult
    isError: bool


class PreparedToolCallPreparation(TypedDict):
    """该调用已通过 ``beforeToolCall``，可以执行。"""

    kind: Literal["prepared"]
    toolCall: AgentToolCall
    tool: AgentTool
    args: Any


type ToolCallPreparation = ImmediateToolCallPreparation | PreparedToolCallPreparation


AgentEventSink = Callable[
    [AgentEvent], Any
]  # 事件接收器：(event) -> Awaitable[None] | None


def extract_tool_calls(message: AssistantMessage) -> list[AgentToolCall]:
    """取出 assistant 消息里的工具调用块；``match`` 之外用标签收窄联合类型。"""
    calls: list[AgentToolCall] = []
    for block in message["content"]:
        if block["type"] == "toolCall":
            calls.append(block)
    return calls


def agent_loop(
    prompts: list[AgentMessage],
    context: AgentContext,
    config: AgentLoopConfig,
    signal: Any = None,
    stream_fn: StreamFn | None = None,
) -> EventStream:
    """用新的 prompt 消息启动 agent 循环。

    prompt 会被加入上下文，并围绕它发出事件。
    """
    stream = create_agent_stream()

    async def _run() -> None:
        messages = await run_agent_loop(
            prompts,
            context,
            config,
            lambda event: stream.push(event),
            signal,
            stream_fn,
        )
        stream.end(messages)

    spawn(_run())
    return stream


def agent_loop_continue(
    context: AgentContext,
    config: AgentLoopConfig,
    signal: Any = None,
    stream_fn: StreamFn | None = None,
) -> EventStream:
    """从当前上下文继续 agent 循环，不添加新消息。

    用于重试——上下文里已经有 user 消息或工具结果。

    **重要：**上下文中的最后一条消息经 ``convertToLlm`` 后必须是 ``user`` 或
    ``toolResult`` 消息，否则 LLM provider 会拒绝请求。这里无法校验，
    因为 ``convertToLlm`` 每回合只调用一次。
    """
    validate_continuation(context)
    stream = create_agent_stream()

    async def _run() -> None:
        messages = await run_agent_loop_continue(
            context,
            config,
            lambda event: stream.push(event),
            signal,
            stream_fn,
        )
        stream.end(messages)

    spawn(_run())
    return stream


def validate_continuation(context: AgentContext) -> None:
    """继续运行要求上下文非空且最后一条不是 assistant 消息。"""
    if not context["messages"]:
        raise ValueError("Cannot continue: no messages in context")
    if context["messages"][-1]["role"] == "assistant":
        raise ValueError("Cannot continue from message role: assistant")


async def run_agent_loop(
    prompts: list[AgentMessage],
    context: AgentContext,
    config: AgentLoopConfig,
    emit: AgentEventSink,
    signal: Any = None,
    stream_fn: StreamFn | None = None,
) -> list[AgentMessage]:
    """运行完整循环：发出 prompt 消息、驱动回合并返回新增消息。"""
    new_messages: list[AgentMessage] = list(prompts)
    current_context: AgentContext = {**context}
    current_context["messages"] = [*context["messages"], *prompts]

    await maybe_await(emit({"type": "agent_start"}))
    await maybe_await(emit({"type": "turn_start"}))
    for prompt in prompts:
        await maybe_await(emit({"type": "message_start", "message": prompt}))
        await maybe_await(emit({"type": "message_end", "message": prompt}))

    await run_loop(current_context, new_messages, config, signal, emit, stream_fn)
    return new_messages


async def run_agent_loop_continue(
    context: AgentContext,
    config: AgentLoopConfig,
    emit: AgentEventSink,
    signal: Any = None,
    stream_fn: StreamFn | None = None,
) -> list[AgentMessage]:
    """从现有上下文继续循环，不添加 prompt 消息。"""
    validate_continuation(context)
    new_messages: list[AgentMessage] = []
    current_context: AgentContext = {**context}

    await maybe_await(emit({"type": "agent_start"}))
    await maybe_await(emit({"type": "turn_start"}))

    await run_loop(current_context, new_messages, config, signal, emit, stream_fn)
    return new_messages


def create_agent_stream() -> EventStream:
    """创建以 agent_end 事件结束的 EventStream。"""
    return EventStream[AgentEvent, list[AgentMessage]](
        lambda event: event["type"] == "agent_end",
        lambda event: event["messages"] if event["type"] == "agent_end" else [],
    )


async def run_loop(
    initial_context: AgentContext,
    new_messages: list[AgentMessage],
    initial_config: AgentLoopConfig,
    signal: Any,
    emit: AgentEventSink,
    stream_fn: StreamFn | None = None,
) -> None:
    """``agent_loop`` 与 ``agent_loop_continue`` 共享的主循环逻辑。

    双层循环：
      - 内层：只要有工具调用或待注入消息就继续（一轮 = 一次模型请求 + 一批工具执行）
      - 外层：内层退出时检查 follow-up 队列，有就再进内层
    """
    current_context = initial_context
    config = initial_config
    first_turn = True
    # 开始时先检查 steering 消息（用户可能在等待期间输入了内容）
    steering = config.get("getSteeringMessages")
    pending_messages: list[AgentMessage] = (await steering()) if steering else []

    # 外层循环：agent 本将停止时若有排队的 follow-up 消息，则继续
    while True:
        has_more_tool_calls = True

        # 内层循环：处理工具调用与 steering 消息
        # ── 内层循环：处理工具调用与 steering 消息 ──
        while has_more_tool_calls or pending_messages:
            if not first_turn:
                await maybe_await(emit({"type": "turn_start"}))
            else:
                first_turn = False

            # 处理待注入消息（在下一次 assistant 响应之前注入）
            if pending_messages:
                for message in pending_messages:
                    await maybe_await(
                        emit({"type": "message_start", "message": message})
                    )
                    await maybe_await(emit({"type": "message_end", "message": message}))
                    current_context["messages"].append(message)
                    new_messages.append(message)
                pending_messages = []

            # ── 一次模型请求：上下文转换 → HTTP SSE → 增量事件 ──
            # 流式生成 assistant 响应
            message = await stream_assistant_response(
                current_context, config, signal, emit, stream_fn
            )
            new_messages.append(message)

            if message["stopReason"] in ("error", "aborted"):
                await maybe_await(
                    emit({"type": "turn_end", "message": message, "toolResults": []})
                )
                await maybe_await(emit({"type": "agent_end", "messages": new_messages}))
                return

            # ── 工具执行：并行或顺序，结果作为 toolResult 消息追加 ──
            # 检查工具调用
            tool_calls = extract_tool_calls(message)

            tool_results: list[ToolResultMessage] = []
            has_more_tool_calls = False
            if tool_calls:
                # stopReason 为 length 表示输出被 token 上限截断，此时工具参数可能
                # 只写了一半；全部判失败，不执行。
                executed_tool_batch = (
                    await fail_tool_calls_from_truncated_message(tool_calls, emit)
                    if message["stopReason"] == "length"
                    else await execute_tool_calls(
                        current_context, message, config, signal, emit
                    )
                )
                tool_results.extend(executed_tool_batch["messages"])
                has_more_tool_calls = not executed_tool_batch["terminate"]

                for result in tool_results:
                    current_context["messages"].append(result)
                    new_messages.append(result)

            await maybe_await(
                emit(
                    {
                        "type": "turn_end",
                        "message": message,
                        "toolResults": tool_results,
                    }
                )
            )

            next_turn_context: ShouldStopAfterTurnContext = {
                "message": message,
                "toolResults": tool_results,
                "context": current_context,
                "newMessages": new_messages,
            }
            prepare_next_turn = config.get("prepareNextTurn")
            next_turn_snapshot = (
                (await maybe_await(prepare_next_turn(next_turn_context)))
                if prepare_next_turn
                else None
            )
            if next_turn_snapshot:
                current_context = next_turn_snapshot.get("context") or current_context
                next_thinking_level = next_turn_snapshot.get("thinkingLevel")
                config: AgentLoopConfig = {**config}
                config["model"] = next_turn_snapshot.get("model") or config["model"]
                if next_thinking_level is None:
                    pass
                elif next_thinking_level == "off":
                    config.pop("reasoning", None)
                else:
                    config["reasoning"] = next_thinking_level

            should_stop_after_turn = config.get("shouldStopAfterTurn")
            if should_stop_after_turn is not None and await maybe_await(
                should_stop_after_turn(
                    {
                        "message": message,
                        "toolResults": tool_results,
                        "context": current_context,
                        "newMessages": new_messages,
                    }
                )
            ):
                await maybe_await(emit({"type": "agent_end", "messages": new_messages}))
                return

            steering = config.get("getSteeringMessages")
            pending_messages = (await steering()) if steering else []

        # ── 外层循环：agent 本将停止，检查 follow-up 队列 ──
        # agent 本将在此停止，检查是否有 follow-up 消息。
        get_follow_up_messages = config.get("getFollowUpMessages")
        follow_up_messages = (
            (await get_follow_up_messages()) if get_follow_up_messages else []
        )
        if follow_up_messages:
            # 放到 pending，交给内层循环处理
            pending_messages = follow_up_messages
            continue

        # 没有更多消息了，退出
        break

    await maybe_await(emit({"type": "agent_end", "messages": new_messages}))


# ── 一次模型请求：transformContext → convertToLlm → HTTP SSE → 增量事件 ──
async def stream_assistant_response(
    context: AgentContext,
    config: AgentLoopConfig,
    signal: Any,
    emit: AgentEventSink,
    stream_fn: StreamFn | None = None,
) -> AssistantMessage:
    """从 LLM 流式获取 assistant 响应。

    AgentMessage[] 在这里被转换成发给 LLM 的 Message[]。
    """
    # 若配置了上下文变换则应用（AgentMessage[] -> AgentMessage[]）
    messages = context["messages"]
    transform_context = cast(
        Callable[..., Awaitable[list[AgentMessage]]] | None,
        config.get("transformContext"),
    )
    if transform_context:
        messages = await transform_context(messages, signal)

    # 转换为 LLM 可用的消息（AgentMessage[] -> Message[]）
    llm_messages = await maybe_await(config["convertToLlm"](messages))

    # 构建 LLM 上下文；None 的可选键不写入
    llm_context: Context = {"messages": llm_messages}
    system_prompt = context.get("systemPrompt")
    if system_prompt is not None:
        llm_context["systemPrompt"] = system_prompt
    tools = context.get("tools")
    if tools is not None:
        # AgentTool 是运行时对象，LLM 层（ai.utils.transcript）按 TypedDict 下标读取，必须在此转换。
        llm_context["tools"] = [
            {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            }
            for tool in tools
        ]

    stream_function = stream_fn or default_stream_fn

    # 解析 API key（对会过期的 token 很重要）
    resolved_api_key = None
    get_api_key = cast(Callable[[str], Any] | None, config.get("getApiKey"))
    if get_api_key:
        resolved_api_key = await maybe_await(get_api_key(config["model"]["provider"]))
    resolved_api_key = resolved_api_key or config.get("apiKey")

    options = {**config}
    if resolved_api_key is not None:
        options["apiKey"] = resolved_api_key
    options["signal"] = signal
    response = await maybe_await(
        stream_function(
            config["model"], llm_context, cast(SimpleStreamOptions, options)
        )
    )

    partial_message: AssistantMessage | None = None
    added_partial = False

    async for event in response:
        match event["type"]:
            case "start":
                partial_message = cast(AssistantMessage, event["partial"])
                context["messages"].append(partial_message)
                added_partial = True
                await maybe_await(
                    emit({"type": "message_start", "message": {**partial_message}})
                )
            case (
                "text_start"
                | "text_delta"
                | "text_end"
                | "thinking_start"
                | "thinking_delta"
                | "thinking_end"
                | "toolcall_start"
                | "toolcall_delta"
                | "toolcall_end"
            ):
                if partial_message is not None:
                    partial_message = cast(AssistantMessage, event["partial"])
                    context["messages"][-1] = partial_message
                    await maybe_await(
                        emit(
                            {
                                "type": "message_update",
                                "assistantMessageEvent": event,
                                "message": {**partial_message},
                            }
                        )
                    )
            case "done" | "error":
                final_message: AssistantMessage = await response.result()
                if added_partial:
                    context["messages"][-1] = final_message
                else:
                    context["messages"].append(final_message)
                if not added_partial:
                    await maybe_await(
                        emit({"type": "message_start", "message": {**final_message}})
                    )
                await maybe_await(
                    emit({"type": "message_end", "message": final_message})
                )
                return final_message

    final_message = await response.result()
    if added_partial:
        context["messages"][-1] = final_message
    else:
        context["messages"].append(final_message)
        await maybe_await(emit({"type": "message_start", "message": {**final_message}}))
    await maybe_await(emit({"type": "message_end", "message": final_message}))
    return final_message


async def fail_tool_calls_from_truncated_message(
    tool_calls: list[AgentToolCall],
    emit: AgentEventSink,
) -> ExecutedToolBatch:
    """把被输出上限截断的 assistant 消息里的工具调用全部判为失败。

    流式工具参数走的是尽力而为的 JSON 修复解析，被截断的参数可能仍然能解析、
    通过校验，但内容不完整。逐个报错，让模型带完整参数重发。
    """
    messages: list[ToolResultMessage] = []
    for tool_call in tool_calls:
        await maybe_await(
            emit(
                {
                    "type": "tool_execution_start",
                    "toolCallId": tool_call["id"],
                    "toolName": tool_call["name"],
                    "args": tool_call["arguments"],
                }
            )
        )
        finalized: FinalizedToolCall = {
            "toolCall": tool_call,
            # 该文案是给模型看的重发指令，与源码保持一致。
            "result": create_error_tool_result(
                f'Tool call "{tool_call["name"]}" was not executed: the response hit '
                "the output token limit, so its arguments may be truncated. "
                "Re-issue the tool call with complete arguments."
            ),
            "isError": True,
        }
        await emit_tool_execution_end(finalized, emit)
        tool_result_message = create_tool_result_message(finalized)
        await emit_tool_result_message(tool_result_message, emit)
        messages.append(tool_result_message)
    return {"messages": messages, "terminate": False}


async def execute_tool_calls(
    current_context: AgentContext,
    assistant_message: AssistantMessage,
    config: AgentLoopConfig,
    signal: Any,
    emit: AgentEventSink,
) -> ExecutedToolBatch:
    """按配置选择顺序或并行方式执行工具调用。"""
    tool_calls = extract_tool_calls(assistant_message)
    tools = current_context.get("tools") or []

    def _tool_execution_mode(tool_call: AgentToolCall) -> str | None:
        tool = next(
            (candidate for candidate in tools if candidate.name == tool_call["name"]),
            None,
        )
        return getattr(tool, "execution_mode", None) if tool is not None else None

    has_sequential_tool_call = any(
        _tool_execution_mode(tool_call) == "sequential" for tool_call in tool_calls
    )
    if config.get("toolExecution") == "sequential" or has_sequential_tool_call:
        return await execute_tool_calls_sequential(
            current_context, assistant_message, tool_calls, config, signal, emit
        )
    return await execute_tool_calls_parallel(
        current_context, assistant_message, tool_calls, config, signal, emit
    )


def _is_aborted(signal: Any) -> bool:
    return bool(signal is not None and getattr(signal, "aborted", False))


async def execute_tool_calls_sequential(
    current_context: AgentContext,
    assistant_message: AssistantMessage,
    tool_calls: list[AgentToolCall],
    config: AgentLoopConfig,
    signal: Any,
    emit: AgentEventSink,
) -> ExecutedToolBatch:
    """逐个执行工具调用并在每个调用后发出事件。"""
    finalized_calls: list[FinalizedToolCall] = []
    messages: list[ToolResultMessage] = []

    for tool_call in tool_calls:
        await maybe_await(
            emit(
                {
                    "type": "tool_execution_start",
                    "toolCallId": tool_call["id"],
                    "toolName": tool_call["name"],
                    "args": tool_call["arguments"],
                }
            )
        )

        preparation = await prepare_tool_call(
            current_context, assistant_message, tool_call, config, signal
        )
        if preparation["kind"] == "immediate":
            finalized: FinalizedToolCall = {
                "toolCall": tool_call,
                "result": preparation["result"],
                "isError": preparation["isError"],
            }
        else:
            executed = await execute_prepared_tool_call(preparation, signal, emit)
            finalized = await finalize_executed_tool_call(
                current_context,
                assistant_message,
                preparation,
                executed,
                config,
                signal,
            )

        await emit_tool_execution_end(finalized, emit)
        tool_result_message = create_tool_result_message(finalized)
        await emit_tool_result_message(tool_result_message, emit)
        finalized_calls.append(finalized)
        messages.append(tool_result_message)

        if _is_aborted(signal):
            break

    return {
        "messages": messages,
        "terminate": should_terminate_tool_batch(finalized_calls),
    }


async def execute_tool_calls_parallel(
    current_context: AgentContext,
    assistant_message: AssistantMessage,
    tool_calls: list[AgentToolCall],
    config: AgentLoopConfig,
    signal: Any,
    emit: AgentEventSink,
) -> ExecutedToolBatch:
    """启动工具调用协程后统一等待并汇总结果。"""
    finalized_calls: list[FinalizedToolCall | Awaitable[FinalizedToolCall]] = []

    for tool_call in tool_calls:
        await maybe_await(
            emit(
                {
                    "type": "tool_execution_start",
                    "toolCallId": tool_call["id"],
                    "toolName": tool_call["name"],
                    "args": tool_call["arguments"],
                }
            )
        )

        preparation = await prepare_tool_call(
            current_context, assistant_message, tool_call, config, signal
        )
        if preparation["kind"] == "immediate":
            finalized: FinalizedToolCall = {
                "toolCall": tool_call,
                "result": preparation["result"],
                "isError": preparation["isError"],
            }
            await emit_tool_execution_end(finalized, emit)
            finalized_calls.append(finalized)
            if _is_aborted(signal):
                break
            continue

        # 源码在 ``Promise.all`` 之前只登记 thunk，等到 gather 时才真正启动。
        # 这里的协程同样在 ``asyncio.gather`` await 时才开始执行；用默认参数
        # 绑定 ``preparation``，避免循环迭代之间发生晚绑定。
        async def _run(
            preparation: PreparedToolCallPreparation = preparation,
        ) -> FinalizedToolCall:
            executed = await execute_prepared_tool_call(preparation, signal, emit)
            finalized_result = await finalize_executed_tool_call(
                current_context,
                assistant_message,
                preparation,
                executed,
                config,
                signal,
            )
            await emit_tool_execution_end(finalized_result, emit)
            return finalized_result

        finalized_calls.append(_run())
        if _is_aborted(signal):
            break

    # ``finalized_calls`` 中既有已完成的立即结果，也有待 await 的协程；
    # 源码正是这样对两者统一处理的。
    async def _resolve(
        entry: FinalizedToolCall | Awaitable[FinalizedToolCall],
    ) -> FinalizedToolCall:
        return entry if isinstance(entry, dict) else await entry

    ordered_finalized_calls = await asyncio.gather(
        *(_resolve(entry) for entry in finalized_calls)
    )
    messages: list[ToolResultMessage] = []
    for finalized in ordered_finalized_calls:
        tool_result_message = create_tool_result_message(finalized)
        await emit_tool_result_message(tool_result_message, emit)
        messages.append(tool_result_message)

    return {
        "messages": messages,
        "terminate": should_terminate_tool_batch(list(ordered_finalized_calls)),
    }


def should_terminate_tool_batch(finalized_calls: list[FinalizedToolCall]) -> bool:
    """所有工具结果都要求 terminate 时返回 True。"""
    return bool(finalized_calls) and all(
        finalized["result"].get("terminate") for finalized in finalized_calls
    )


def prepare_tool_call_arguments(
    tool: AgentTool, tool_call: AgentToolCall
) -> AgentToolCall:
    """应用工具的 prepare_arguments 预处理参数。"""
    prepare_arguments = getattr(tool, "prepare_arguments", None)
    if not prepare_arguments:
        return tool_call
    prepared_arguments = prepare_arguments(tool_call["arguments"])
    if prepared_arguments is tool_call["arguments"]:
        return tool_call
    return {**tool_call, "arguments": prepared_arguments}


async def prepare_tool_call(
    current_context: AgentContext,
    assistant_message: AssistantMessage,
    tool_call: AgentToolCall,
    config: AgentLoopConfig,
    signal: Any,
) -> ToolCallPreparation:
    """校验参数、运行 before_tool_call，返回可执行或立即错误。"""
    tools = current_context.get("tools") or []
    tool = next(
        (candidate for candidate in tools if candidate.name == tool_call["name"]), None
    )
    if tool is None:
        return {
            "kind": "immediate",
            "result": create_error_tool_result(f"Tool {tool_call['name']} not found"),
            "isError": True,
        }

    try:
        prepared_tool_call = prepare_tool_call_arguments(tool, tool_call)
        validated_args = validate_tool_arguments(
            {
                "name": tool.name,
                "description": getattr(tool, "description", ""),
                "parameters": tool.parameters,
            },
            prepared_tool_call,
        )
        before_tool_call = config.get("beforeToolCall")
        if before_tool_call:
            before_result = await before_tool_call(
                {
                    "assistantMessage": assistant_message,
                    "toolCall": tool_call,
                    "args": validated_args,
                    "context": current_context,
                },
                signal,
            )
            if _is_aborted(signal):
                return {
                    "kind": "immediate",
                    "result": create_error_tool_result("Operation aborted"),
                    "isError": True,
                }
            if before_result is not None and before_result.get("block"):
                return {
                    "kind": "immediate",
                    "result": create_error_tool_result(
                        before_result.get("reason") or "Tool execution was blocked"
                    ),
                    "isError": True,
                }
        if _is_aborted(signal):
            return {
                "kind": "immediate",
                "result": create_error_tool_result("Operation aborted"),
                "isError": True,
            }
        return {
            "kind": "prepared",
            "toolCall": tool_call,
            "tool": tool,
            "args": validated_args,
        }
    except Exception as error:  # noqa: BLE001 - 工具准备失败编码为错误结果
        return {
            "kind": "immediate",
            "result": create_error_tool_result(str(error)),
            "isError": True,
        }


async def execute_prepared_tool_call(
    prepared: PreparedToolCallPreparation,
    signal: Any,
    emit: AgentEventSink,
) -> ToolCallExecution:
    """调用工具的 execute，并把异常编码为错误结果。"""
    update_events: list[Any] = []
    accepting_updates = True

    def on_update(partial_result: AgentToolResult) -> None:
        nonlocal accepting_updates
        if not accepting_updates:
            return
        update_events.append(
            emit(
                {
                    "type": "tool_execution_update",
                    "toolCallId": prepared["toolCall"]["id"],
                    "toolName": prepared["toolCall"]["name"],
                    "args": prepared["toolCall"]["arguments"],
                    "partialResult": partial_result,
                }
            )
        )

    try:
        result = await prepared["tool"].execute(
            prepared["toolCall"]["id"], prepared["args"], signal, on_update
        )
        accepting_updates = False
        for update in update_events:
            await maybe_await(update)
        return {"result": result, "isError": False}
    except Exception as error:  # noqa: BLE001 - 工具执行失败编码为错误结果
        accepting_updates = False
        for update in update_events:
            await maybe_await(update)
        return {"result": create_error_tool_result(str(error)), "isError": True}
    finally:
        accepting_updates = False


async def finalize_executed_tool_call(
    current_context: AgentContext,
    assistant_message: AssistantMessage,
    prepared: PreparedToolCallPreparation,
    executed: ToolCallExecution,
    config: AgentLoopConfig,
    signal: Any,
) -> FinalizedToolCall:
    """运行 after_tool_call，合并结果补丁。"""
    result = executed["result"]
    is_error = executed["isError"]

    after_tool_call = config.get("afterToolCall")
    if after_tool_call:
        try:
            after_result = await after_tool_call(
                {
                    "assistantMessage": assistant_message,
                    "toolCall": prepared["toolCall"],
                    "args": prepared["args"],
                    "result": result,
                    "isError": is_error,
                    "context": current_context,
                },
                signal,
            )
            if after_result:
                # 逐字段覆盖：只有补丁里显式给出且不为 None 的字段才生效
                patched: AgentToolResult = {**result}
                content = after_result.get("content")
                if content is not None:
                    patched["content"] = content
                details = after_result.get("details")
                if details is not None:
                    patched["details"] = details
                terminate = after_result.get("terminate")
                if terminate is not None:
                    patched["terminate"] = terminate
                result = patched
                is_error_patch = after_result.get("isError")
                if is_error_patch is not None:
                    is_error = is_error_patch
        except Exception as error:  # noqa: BLE001 - after 钩子失败编码为错误结果
            result = create_error_tool_result(str(error))
            is_error = True

    return {"toolCall": prepared["toolCall"], "result": result, "isError": is_error}


def create_error_tool_result(message: str) -> AgentToolResult:
    """构造只含错误文本的工具结果。"""
    return {"content": [{"type": "text", "text": message}], "details": {}}


async def emit_tool_execution_end(
    finalized: FinalizedToolCall, emit: AgentEventSink
) -> None:
    """发出 tool_execution_end 事件。"""
    await maybe_await(
        emit(
            {
                "type": "tool_execution_end",
                "toolCallId": finalized["toolCall"]["id"],
                "toolName": finalized["toolCall"]["name"],
                "result": finalized["result"],
                "isError": finalized["isError"],
            }
        )
    )


def create_tool_result_message(finalized: FinalizedToolCall) -> ToolResultMessage:
    """把最终工具结果转换为 toolResult 消息。"""
    return {
        "role": "toolResult",
        "toolCallId": finalized["toolCall"]["id"],
        "toolName": finalized["toolCall"]["name"],
        "content": finalized["result"]["content"],
        "details": finalized["result"].get("details"),
        "isError": finalized["isError"],
        "timestamp": now_ms(),
    }


async def emit_tool_result_message(
    tool_result_message: ToolResultMessage, emit: AgentEventSink
) -> None:
    """发出工具结果消息的 start/end 事件。"""
    await maybe_await(emit({"type": "message_start", "message": tool_result_message}))
    await maybe_await(emit({"type": "message_end", "message": tool_result_message}))

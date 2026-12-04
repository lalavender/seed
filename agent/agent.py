"""有状态的 agent：在底层循环之上维护会话记录、事件与消息队列。"""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any, TypedDict

from ai.types import (
    ImageContent,
    Message,
    Model,
    TextContent,
    ThinkingBudgets,
)

from .abort import AbortController
from .agent_loop import default_stream_fn, run_agent_loop, run_agent_loop_continue
from .types import (
    AfterToolCallResult,
    AgentContext,
    AgentEvent,
    AgentLoopConfig,
    AgentMessage,
    AgentState,
    AgentTool,
    BeforeToolCallResult,
    QueueMode,
    StreamFn,
    ThinkingLevel,
    ToolExecutionMode,
    create_failure_message,
)
from .utils import maybe_await, now_ms


def default_convert_to_llm(messages: list[AgentMessage]) -> list[Message]:
    """挑出能发给 LLM 的消息，丢弃 bashExecution 等只用于 UI 的 app 消息。"""
    converted: list[Message] = []
    for message in messages:
        match message["role"]:
            case "system" | "user" | "assistant" | "toolResult":
                converted.append(message)
    return converted


DEFAULT_MODEL: Model = {
    "id": "unknown",
    "name": "unknown",
    "api": "unknown",
    "provider": "unknown",
    "baseUrl": "",
    "reasoning": False,
    "input": [],
    "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
    "contextWindow": 0,
    "maxTokens": 0,
}


class AgentStateOptions(TypedDict, total=False):
    """构造 :class:`AgentState` 时可选的初始字段。"""

    systemPrompt: str
    model: Model | None
    thinkingLevel: ThinkingLevel
    tools: list[AgentTool]
    messages: list[AgentMessage]


class AgentOptions(TypedDict, total=False):
    """构造 :class:`Agent` 的选项。"""

    initialState: AgentStateOptions
    convertToLlm: Callable[[list[AgentMessage]], Any]
    transformContext: Callable[..., Awaitable[list[AgentMessage]]]
    streamFn: StreamFn
    getApiKey: Callable[[str], Any]
    onPayload: Any
    onResponse: Any
    beforeToolCall: Callable[..., Awaitable[BeforeToolCallResult | None]]
    afterToolCall: Callable[..., Awaitable[AfterToolCallResult | None]]
    prepareNextTurn: Callable[[Any], Any]
    steeringMode: QueueMode
    followUpMode: QueueMode
    sessionId: str
    thinkingBudgets: ThinkingBudgets | None
    transport: str
    maxRetryDelayMs: int | None
    toolExecution: ToolExecutionMode


class PendingMessageQueue:
    """按 ``all`` / ``one-at-a-time`` 语义排空的消息队列。"""

    def __init__(self, mode: QueueMode) -> None:
        self.mode: QueueMode = mode
        self.messages: deque[AgentMessage] = deque()

    def enqueue(self, message: AgentMessage) -> None:
        """加入队列。"""
        self.messages.append(message)

    def has_items(self) -> bool:
        """队列非空时返回 True。"""
        return bool(self.messages)

    def drain(self) -> list[AgentMessage]:
        """按队列模式取出一批消息。"""
        if self.mode == "all":
            drained = list(self.messages)
            self.messages.clear()
            return drained

        if not self.messages:
            return []
        return [self.messages.popleft()]

    def clear(self) -> None:
        """清空队列。"""
        self.messages.clear()


class ActiveRun:
    """一次正在进行的 prompt：Promise、abort 控制器与 resolver。"""

    def __init__(
        self,
        promise: asyncio.Future,
        resolve: Callable[[], None],
        abort_controller: AbortController,
    ) -> None:
        self.promise = promise
        self.resolve = resolve
        self.abort_controller = abort_controller


class _AgentStateData(TypedDict):
    """Agent 内部可变状态；外部只能通过 Agent 的方法提交变更。"""

    system_prompt: str
    model: Model
    thinking_level: ThinkingLevel
    tools: list[AgentTool]
    messages: list[AgentMessage]
    is_streaming: bool


class Agent:
    """底层 agent 循环的有状态包装器。

    ``Agent`` 持有当前会话记录、发出生命周期事件、执行工具，并暴露
    steering 与 follow-up 消息的排队 API。
    """

    def __init__(self, options: AgentOptions | None = None, **kwargs: Any) -> None:
        opts: dict[str, Any] = {**(options or {}), **kwargs}

        initial_state = opts.get("initialState") or {}
        self._state: _AgentStateData = {
            "system_prompt": initial_state.get("systemPrompt", ""),
            "model": initial_state.get("model") or DEFAULT_MODEL,
            "thinking_level": initial_state.get("thinkingLevel", "off"),
            "tools": list(initial_state.get("tools") or []),
            "messages": list(initial_state.get("messages") or []),
            "is_streaming": False,
        }
        self._listeners: list[Callable[[AgentEvent, Any], Any]] = []
        self._active_run: ActiveRun | None = None

        self.convert_to_llm: Callable[[list[AgentMessage]], Any] = (
            opts.get("convertToLlm") or default_convert_to_llm
        )
        self.transform_context: Callable[..., Awaitable[list[AgentMessage]]] | None = (
            opts.get("transformContext")
        )
        self.stream_fn: StreamFn = opts.get("streamFn") or default_stream_fn
        self.get_api_key: Callable[[str], Any] | None = opts.get("getApiKey")
        self.on_payload: Any = opts.get("onPayload")
        self.on_response: Any = opts.get("onResponse")
        self._tool_call_hooks: list[
            tuple[
                Callable[..., Awaitable[BeforeToolCallResult | None]] | None,
                Callable[..., Awaitable[AfterToolCallResult | None]] | None,
            ]
        ] = []
        before_tool_call: (
            Callable[..., Awaitable[BeforeToolCallResult | None]] | None
        ) = opts.get("beforeToolCall")
        after_tool_call: Callable[..., Awaitable[AfterToolCallResult | None]] | None = (
            opts.get("afterToolCall")
        )
        if before_tool_call is not None or after_tool_call is not None:
            self._tool_call_hooks.append((before_tool_call, after_tool_call))
        self.prepare_next_turn: Callable[[Any], Any] | None = opts.get(
            "prepareNextTurn"
        )

        self._steering_queue = PendingMessageQueue(
            opts.get("steeringMode") or "one-at-a-time"
        )
        self._follow_up_queue = PendingMessageQueue(
            opts.get("followUpMode") or "one-at-a-time"
        )

        self.session_id: str | None = opts.get("sessionId")
        self.thinking_budgets: ThinkingBudgets | None = opts.get("thinkingBudgets")
        self.transport: Any = opts.get("transport") or "auto"
        self.max_retry_delay_ms: int | None = opts.get("maxRetryDelayMs")
        self.tool_execution: ToolExecutionMode = opts.get("toolExecution") or "parallel"

    def add_tool_call_hooks(
        self,
        before: Callable[..., Awaitable[BeforeToolCallResult | None]] | None,
        after: Callable[..., Awaitable[AfterToolCallResult | None]] | None,
    ) -> None:
        """安装工具调用前后钩子；后安装的替换先前的。"""
        self._tool_call_hooks.append((before, after))

    # ------------------------------------------------------------------
    # 订阅与状态
    # ------------------------------------------------------------------

    def subscribe(
        self, listener: Callable[[AgentEvent, Any], Any]
    ) -> Callable[[], None]:
        """订阅 agent 生命周期事件。

        监听器返回的 promise 按订阅顺序 await，并计入当前 run 的结算。
        监听器还会收到当前 run 的 abort signal。

        ``agent_end`` 是一次 run 最后发出的事件，但在该事件的所有监听器
        结算之前，agent 不会进入 idle 状态。
        """
        self._listeners.append(listener)

        def _unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _unsubscribe

    @property
    def state(self) -> AgentState:
        """当前 agent 状态的快照。

        变更通过 :meth:`set_model`、:meth:`set_messages` 等方法提交。
        """
        return AgentState(
            system_prompt=self._state["system_prompt"],
            model=self._state["model"],
            thinking_level=self._state["thinking_level"],
            tools=self._state["tools"],
            messages=self._state["messages"],
            is_streaming=self._state["is_streaming"],
        )

    def set_model(self, model: Model | None) -> None:
        """替换当前模型。"""
        self._state.update({"model": model or DEFAULT_MODEL})

    def set_thinking_level(self, level: ThinkingLevel) -> None:
        """替换当前 thinking 级别。"""
        self._state.update({"thinking_level": level})

    def set_system_prompt(self, prompt: str) -> None:
        """替换当前系统提示词。"""
        self._state.update({"system_prompt": prompt})

    def set_tools(self, tools: list[AgentTool]) -> None:
        """替换当前工具列表。"""
        self._state.update({"tools": list(tools)})

    def set_messages(self, messages: list[AgentMessage]) -> None:
        """替换会话记录。"""
        self._state.update({"messages": list(messages)})

    def append_message(self, message: AgentMessage) -> None:
        """向会话记录追加一条消息。"""
        self._state["messages"].append(message)

    @property
    def steering_mode(self) -> QueueMode:
        """控制排空 steering 消息的方式。"""
        return self._steering_queue.mode

    @steering_mode.setter
    def steering_mode(self, mode: QueueMode) -> None:
        self._steering_queue.mode = mode

    @property
    def follow_up_mode(self) -> QueueMode:
        """控制排空 follow-up 消息的方式。"""
        return self._follow_up_queue.mode

    @follow_up_mode.setter
    def follow_up_mode(self, mode: QueueMode) -> None:
        self._follow_up_queue.mode = mode

    def steer(self, message: AgentMessage) -> None:
        """排队一条消息，在当前 assistant 回合结束后注入。"""
        self._steering_queue.enqueue(message)

    def follow_up(self, message: AgentMessage) -> None:
        """排队一条消息，仅在 agent 本将停止时运行。"""
        self._follow_up_queue.enqueue(message)

    def clear_steering_queue(self) -> None:
        """清空所有已排队的 steering 消息。"""
        self._steering_queue.clear()

    def clear_follow_up_queue(self) -> None:
        """清空所有已排队的 follow-up 消息。"""
        self._follow_up_queue.clear()

    def clear_all_queues(self) -> None:
        """清空所有已排队的 steering 与 follow-up 消息。"""
        self.clear_steering_queue()
        self.clear_follow_up_queue()

    def has_queued_messages(self) -> bool:
        """任一队列仍有消息时返回 True。"""
        return self._steering_queue.has_items() or self._follow_up_queue.has_items()

    @property
    def signal(self) -> Any:
        """当前 run 的 abort signal；没有 run 时为 None。"""
        return self._active_run.abort_controller.signal if self._active_run else None

    def abort(self) -> None:
        """中止当前 run（如果有）。"""
        if self._active_run:
            self._active_run.abort_controller.abort()

    async def wait_for_idle(self) -> None:
        """当前 run 及其 await 的监听器全部完成后 resolve。

        该等待在 ``agent_end`` 的监听器结算之后才结束。
        """
        if self._active_run is None:
            return
        await asyncio.shield(self._active_run.promise)

    async def prompt(
        self,
        input: str | AgentMessage | list[AgentMessage],
        images: list[ImageContent] | None = None,
    ) -> None:
        """从文本、单条消息或一批消息开始新的 prompt。"""
        if self._active_run:
            raise RuntimeError(
                "Agent 已在处理 prompt：请用 steer() / followUp() 排队，或等待其完成。"
            )
        messages = self.normalize_prompt_input(input, images)
        await self.run_prompt_messages(messages)

    async def continue_(self) -> None:
        """从当前会话记录继续。

        最后一条消息必须是 user 或 tool-result 消息。
        """
        if self._active_run:
            raise RuntimeError("Agent 已在处理中：请等待完成后再继续。")

        last_message = self._state["messages"][-1] if self._state["messages"] else None
        if not last_message:
            raise RuntimeError("没有可供继续的消息")

        if last_message["role"] == "assistant":
            queued_steering = self._steering_queue.drain()
            if queued_steering:
                await self.run_prompt_messages(
                    queued_steering, {"skip_initial_steering_poll": True}
                )
                return

            queued_follow_ups = self._follow_up_queue.drain()
            if queued_follow_ups:
                await self.run_prompt_messages(queued_follow_ups)
                return

            raise RuntimeError("无法从 assistant 角色的消息继续")

        await self.run_continuation()

    def normalize_prompt_input(
        self,
        input: str | AgentMessage | list[AgentMessage],
        images: list[ImageContent] | None = None,
    ) -> list[AgentMessage]:
        """把 prompt 输入规整为消息列表，文本会包装成 user 消息。"""
        if isinstance(input, list):
            return input

        if not isinstance(input, str):
            return [input]

        content: list[TextContent | ImageContent] = [{"type": "text", "text": input}]
        if images:
            content.extend(images)
        return [{"role": "user", "content": content, "timestamp": now_ms()}]

    # ------------------------------------------------------------------
    # 内部实现
    # ------------------------------------------------------------------

    async def run_prompt_messages(
        self,
        messages: list[AgentMessage],
        options: dict[str, Any] | None = None,
    ) -> None:
        """用给定消息启动一次 run。"""

        async def _executor(signal: Any) -> None:
            await run_agent_loop(
                messages,
                self.create_context_snapshot(),
                self.create_loop_config(options),
                lambda event: self.process_events(event),
                signal,
                self.stream_fn,
            )

        await self.run_with_lifecycle(_executor)

    async def run_continuation(self) -> None:
        """从当前会话记录继续一次 run。"""

        async def _executor(signal: Any) -> None:
            await run_agent_loop_continue(
                self.create_context_snapshot(),
                self.create_loop_config(),
                lambda event: self.process_events(event),
                signal,
                self.stream_fn,
            )

        await self.run_with_lifecycle(_executor)

    def create_context_snapshot(self) -> AgentContext:
        """把当前状态拷贝成一份可在循环中消费的上下文快照。"""
        return {
            "systemPrompt": self._state["system_prompt"],
            "messages": list(self._state["messages"]),
            "tools": list(self._state["tools"]),
        }

    def create_loop_config(
        self, options: dict[str, Any] | None = None
    ) -> AgentLoopConfig:
        """把 agent 配置映射为低层循环配置；未给出的可选字段不写入。"""
        skip_initial_steering_poll = bool(
            (options or {}).get("skip_initial_steering_poll") is True
        )

        async def prepare_next_turn_callback(_context: Any = None) -> Any:
            if self.prepare_next_turn is None:
                return None
            return await maybe_await(self.prepare_next_turn(self.signal))

        async def get_steering_messages() -> list[AgentMessage]:
            nonlocal skip_initial_steering_poll
            if skip_initial_steering_poll:
                skip_initial_steering_poll = False
                return []
            return self._steering_queue.drain()

        async def get_follow_up_messages() -> list[AgentMessage]:
            return self._follow_up_queue.drain()

        model = self._state["model"] or DEFAULT_MODEL
        config: AgentLoopConfig = {
            "model": model,
            "convertToLlm": self.convert_to_llm,
            "toolExecution": self.tool_execution,
            "getSteeringMessages": get_steering_messages,
            "getFollowUpMessages": get_follow_up_messages,
        }
        if self._state["thinking_level"] != "off":
            config["reasoning"] = self._state["thinking_level"]
        if self.session_id is not None:
            config["sessionId"] = self.session_id
        if self.on_payload is not None:
            config["onPayload"] = self.on_payload
        if self.on_response is not None:
            config["onResponse"] = self.on_response
        if self.transport is not None:
            config["transport"] = self.transport
        if self.thinking_budgets is not None:
            config["thinkingBudgets"] = self.thinking_budgets
        if self.max_retry_delay_ms is not None:
            config["maxRetryDelayMs"] = self.max_retry_delay_ms
        before_tool_call, after_tool_call = (
            self._tool_call_hooks[-1] if self._tool_call_hooks else (None, None)
        )
        if before_tool_call is not None:
            config["beforeToolCall"] = before_tool_call
        if after_tool_call is not None:
            config["afterToolCall"] = after_tool_call
        if self.prepare_next_turn is not None:
            config["prepareNextTurn"] = prepare_next_turn_callback
        if self.transform_context is not None:
            config["transformContext"] = self.transform_context
        if self.get_api_key is not None:
            config["getApiKey"] = self.get_api_key
        return config

    async def run_with_lifecycle(
        self, executor: Callable[[Any], Awaitable[None]]
    ) -> None:
        """创建一次 run 的生命周期，并执行 ``executor``。"""
        if self._active_run:
            raise RuntimeError("Agent 已在处理中。")

        abort_controller = AbortController()
        loop = asyncio.get_running_loop()
        promise: asyncio.Future = loop.create_future()

        def resolve_promise() -> None:
            if not promise.done():
                promise.set_result(None)

        self._active_run = ActiveRun(promise, resolve_promise, abort_controller)

        self._state.update({"is_streaming": True})

        try:
            await executor(abort_controller.signal)
        except Exception as error:  # noqa: BLE001 - 运行失败统一编码为错误消息
            await self.handle_run_failure(error, abort_controller.signal.aborted)
        finally:
            self.finish_run()

    async def handle_run_failure(self, error: Any, aborted: bool) -> None:
        """把一次 run 的失败编码为 assistant 错误消息并广播事件。"""
        failure_message = create_failure_message(
            self._state["model"] or DEFAULT_MODEL, error, aborted
        )
        await self.process_events({"type": "message_start", "message": failure_message})
        await self.process_events({"type": "message_end", "message": failure_message})
        await self.process_events(
            {"type": "turn_end", "message": failure_message, "toolResults": []}
        )
        await self.process_events({"type": "agent_end", "messages": [failure_message]})

    def finish_run(self) -> None:
        """结束当前 run：清理运行时状态并 resolve promise。"""
        self._state.update({"is_streaming": False})
        if self._active_run:
            self._active_run.resolve()
        self._active_run = None

    async def process_events(self, event: AgentEvent) -> None:
        """先把 ``message_end`` 加入会话记录，再按订阅顺序 await 监听器。

        ``agent_end`` 只表示不会再发出更多循环事件。该事件的所有监听器
        结算、且 ``finishRun()`` 清理完运行时状态之后，run 才算进入 idle。
        """
        if event["type"] == "message_end":
            self._state["messages"].append(event["message"])

        signal = self._active_run.abort_controller.signal if self._active_run else None
        if signal is None:
            raise RuntimeError("Agent 监听器在无活动 run 的情况下被调用")
        for listener in list(self._listeners):
            await maybe_await(listener(event, signal))

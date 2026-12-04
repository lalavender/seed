import asyncio
import unittest

from agent.abort import AbortController
from agent.agent_loop import run_agent_loop, run_agent_loop_continue
from agent.types import AgentToolDefinition, agent_tool_result
from ai.types import empty_usage

from .helpers import (
    assistant_message,
    message_text,
    model,
    stream_from_message,
    tool_call,
    user_message,
)


def identity_converter(messages):
    return [
        message
        for message in messages
        if message.get("role") in ("user", "assistant", "toolResult")
    ]


def text_tool(
    name: str, output: str, delay: float = 0.0, terminate: bool | None = None, **kwargs
):
    updates = []

    async def execute(tool_call_id, params, signal=None, on_update=None):
        updates.append(tool_call_id)
        if delay:
            await asyncio.sleep(delay)
        if on_update is not None:
            on_update(agent_tool_result([{"type": "text", "text": "partial"}], None))
        return agent_tool_result(
            [{"type": "text", "text": output}], {"params": params}, terminate
        )

    return AgentToolDefinition(
        name=name,
        description=name,
        parameters={"type": "object", "properties": {}},
        label=name,
        execute=execute,
        **kwargs,
    )


def config(**overrides):
    base = {"model": model(), "convertToLlm": identity_converter}
    base.update(overrides)
    return base


async def run_loop_to_end(prompts, context, cfg, stream_fn, signal=None):
    events = []

    async def emit(event):
        events.append(event)

    messages = await run_agent_loop(prompts, context, cfg, emit, signal, stream_fn)
    return events, messages


class AgentLoopTest(unittest.IsolatedAsyncioTestCase):
    async def test_emits_events_and_returns_messages(self) -> None:
        context = {"systemPrompt": "You are helpful.", "messages": [], "tools": []}
        prompt = user_message("Hello")
        cfg = config()
        events, messages = await run_loop_to_end(
            [prompt],
            context,
            cfg,
            lambda _m, _c, _o: stream_from_message(assistant_message("Hi there!")),
        )
        self.assertEqual(len(messages), 2)
        self.assertEqual(
            [message["role"] for message in messages], ["user", "assistant"]
        )
        self.assertEqual(
            [event["type"] for event in events],
            [
                "agent_start",
                "turn_start",
                "message_start",
                "message_end",
                "message_start",
                "message_update",
                "message_update",
                "message_update",
                "message_end",
                "turn_end",
                "agent_end",
            ],
        )
        self.assertEqual(events[-1]["messages"], messages)

    async def test_custom_messages_via_convert_to_llm(self) -> None:
        context = {"systemPrompt": "", "messages": [], "tools": []}
        custom = {"role": "notification", "text": "ui only"}
        converted = []

        def convert(messages):
            converted.append([message["role"] for message in messages])
            return identity_converter(messages)

        seen_context = {}

        def stream_fn(_model, llm_context, _options):
            seen_context["messages"] = [
                message["role"] for message in llm_context["messages"]
            ]
            return stream_from_message(assistant_message("ok"))

        _events, messages = await run_loop_to_end(
            [custom, user_message("hi")],
            context,
            config(convertToLlm=convert),
            stream_fn,
        )
        self.assertEqual(converted[0], ["notification", "user"])
        self.assertEqual(seen_context["messages"], ["user"])
        self.assertEqual(
            [message["role"] for message in messages],
            ["notification", "user", "assistant"],
        )

    async def test_transform_context_before_convert(self) -> None:
        calls = []

        async def transform_context(messages, signal=None):
            calls.append("transform")
            return messages + [{"role": "user", "content": "injected", "timestamp": 0}]

        def convert(messages):
            calls.append("convert")
            return identity_converter(messages)

        ctx = {"systemPrompt": "", "messages": [], "tools": []}
        seen = {}

        def stream_fn(_model, llm_context, _options):
            seen["texts"] = [
                message_text(message) for message in llm_context["messages"]
            ]
            return stream_from_message(assistant_message("ok"))

        await run_loop_to_end(
            [user_message("hi")],
            ctx,
            config(convertToLlm=convert, transformContext=transform_context),
            stream_fn,
        )
        self.assertEqual(calls, ["transform", "convert"])
        self.assertEqual(seen["texts"], ["hi", "injected"])

    async def test_tool_calls_and_results(self) -> None:
        context = {
            "systemPrompt": "",
            "messages": [],
            "tools": [text_tool("echo", "echoed")],
        }
        message = assistant_message(
            "",
            content=[tool_call("call-1", "echo", {"value": "x"})],
            stop_reason="toolUse",
        )
        responses = [message, assistant_message("done")]

        def stream_fn(_model, _context, _options):
            return stream_from_message(responses.pop(0))

        events, messages = await run_loop_to_end(
            [user_message("run")], context, config(), stream_fn
        )
        self.assertEqual(
            [m["role"] for m in messages],
            ["user", "assistant", "toolResult", "assistant"],
        )
        self.assertIn("tool_execution_start", [event["type"] for event in events])
        self.assertIn("tool_execution_end", [event["type"] for event in events])
        tool_result = messages[2]
        self.assertEqual(tool_result["toolCallId"], "call-1")
        self.assertEqual(tool_result["toolName"], "echo")
        self.assertEqual(tool_result["content"][0]["text"], "echoed")
        self.assertFalse(tool_result["isError"])
        # The loop works on a copy of the context (as the source does), so the
        # caller's message list is untouched.
        self.assertEqual(context["messages"], [])

    async def test_before_tool_call_blocks_and_mutates_args(self) -> None:
        seen_args = []
        blocks = [False, True]

        async def before_tool_call(context, signal=None):
            if blocks.pop(0):
                return {"block": True, "reason": "not allowed"}
            context["args"]["value"] = "mutated"
            seen_args.append(context["args"])
            return None

        tool = text_tool("echo", "echoed")
        context = {"systemPrompt": "", "messages": [], "tools": [tool]}
        responses = [
            assistant_message(
                "",
                content=[tool_call("call-1", "echo", {"value": "x"})],
                stop_reason="toolUse",
            ),
            assistant_message(
                "",
                content=[tool_call("call-2", "echo", {"value": "y"})],
                stop_reason="toolUse",
            ),
            assistant_message("done"),
        ]

        def stream_fn(_model, _context, _options):
            return stream_from_message(responses.pop(0))

        _events, messages = await run_loop_to_end(
            [user_message("run")],
            context,
            config(beforeToolCall=before_tool_call),
            stream_fn,
        )
        self.assertEqual(seen_args[0]["value"], "mutated")
        # The tool saw the mutated args even though the source declared "x".
        results = [
            message for message in messages if message.get("role") == "toolResult"
        ]
        self.assertTrue(results[0]["content"][0]["text"].startswith("echoed"))
        self.assertTrue(results[1]["isError"])
        self.assertIn("not allowed", results[1]["content"][0]["text"])

    async def test_prepare_arguments(self) -> None:
        seen = {}

        async def execute(tool_call_id, params, signal=None, on_update=None):
            seen["params"] = params
            return agent_tool_result([{"type": "text", "text": "ok"}], None)

        tool = AgentToolDefinition(
            name="prep",
            parameters={
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
            },
            execute=execute,
            prepare_arguments=lambda args: {"value": str(args.get("value", ""))},
        )
        context = {"systemPrompt": "", "messages": [], "tools": [tool]}
        responses = [
            assistant_message(
                "",
                content=[tool_call("call-1", "prep", {"value": 42})],
                stop_reason="toolUse",
            ),
            assistant_message("done"),
        ]

        await run_loop_to_end(
            [user_message("run")],
            context,
            config(),
            lambda _m, _c, _o: stream_from_message(responses.pop(0)),
        )
        self.assertEqual(seen["params"]["value"], "42")

    async def test_invalid_arguments_produce_error_result(self) -> None:
        tool = text_tool("echo", "echoed")
        tool.parameters = {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
        }
        context = {"systemPrompt": "", "messages": [], "tools": [tool]}
        responses = [
            assistant_message(
                "", content=[tool_call("call-1", "echo", {})], stop_reason="toolUse"
            ),
            assistant_message("done"),
        ]
        _, messages = await run_loop_to_end(
            [user_message("run")],
            context,
            config(),
            lambda _m, _c, _o: stream_from_message(responses.pop(0)),
        )
        results = [
            message for message in messages if message.get("role") == "toolResult"
        ]
        self.assertTrue(results[0]["isError"])
        self.assertIn("Validation failed for tool", results[0]["content"][0]["text"])

    async def test_parallel_completion_order_and_source_order(self) -> None:
        context = {
            "systemPrompt": "",
            "messages": [],
            "tools": [
                text_tool("slow", "slow result", delay=0.05),
                text_tool("fast", "fast result"),
            ],
        }
        responses = [
            assistant_message(
                "",
                content=[
                    tool_call("call-slow", "slow", {}),
                    tool_call("call-fast", "fast", {}),
                ],
                stop_reason="toolUse",
            ),
            assistant_message("done"),
        ]
        events, messages = await run_loop_to_end(
            [user_message("run")],
            context,
            config(),
            lambda _m, _c, _o: stream_from_message(responses.pop(0)),
        )
        end_order = [
            event["toolCallId"]
            for event in events
            if event["type"] == "tool_execution_end"
        ]
        self.assertEqual(end_order, ["call-fast", "call-slow"])
        results = [
            message for message in messages if message.get("role") == "toolResult"
        ]
        self.assertEqual([message["toolName"] for message in results], ["slow", "fast"])

    async def test_tool_updates_are_emitted(self) -> None:
        context = {
            "systemPrompt": "",
            "messages": [],
            "tools": [text_tool("echo", "echoed")],
        }
        responses = [
            assistant_message(
                "", content=[tool_call("call-1", "echo", {})], stop_reason="toolUse"
            ),
            assistant_message("done"),
        ]
        events, _ = await run_loop_to_end(
            [user_message("run")],
            context,
            config(),
            lambda _m, _c, _o: stream_from_message(responses.pop(0)),
        )
        updates = [
            event for event in events if event["type"] == "tool_execution_update"
        ]
        self.assertEqual(updates[0]["partialResult"]["content"][0]["text"], "partial")

    async def test_steering_messages_are_injected_after_tool_calls(self) -> None:
        executed = []
        delivered = False
        steering_message = {"role": "user", "content": "steer", "timestamp": 0}

        async def execute(tool_call_id, params, signal=None, on_update=None):
            executed.append(tool_call_id)
            return agent_tool_result([{"type": "text", "text": "echoed"}], None)

        tool = AgentToolDefinition(
            name="echo",
            description="echo",
            parameters={"type": "object", "properties": {}},
            label="echo",
            execute=execute,
        )
        context = {"systemPrompt": "", "messages": [], "tools": [tool]}
        responses = [
            assistant_message(
                "", content=[tool_call("call-1", "echo", {})], stop_reason="toolUse"
            ),
            assistant_message("done"),
        ]

        async def get_steering_messages():
            nonlocal delivered
            # Only delivered once the tool has run, so this checks the
            # after-tool-calls injection path rather than the initial drain.
            if executed and not delivered:
                delivered = True
                return [steering_message]
            return []

        events, messages = await run_loop_to_end(
            [user_message("run")],
            context,
            config(getSteeringMessages=get_steering_messages),
            lambda _m, _c, _o: stream_from_message(responses.pop(0)),
        )
        self.assertEqual(
            [message["role"] for message in messages],
            ["user", "assistant", "toolResult", "user", "assistant"],
        )
        self.assertEqual(
            [event["type"] for event in events if event["type"] == "turn_start"].count(
                "turn_start"
            ),
            2,
        )
        message_starts = [
            event["message"]["role"]
            for event in events
            if event["type"] == "message_start"
        ]
        self.assertLess(
            message_starts.index("toolResult"),
            message_starts.index("user", 1) if message_starts.count("user") > 1 else -1,
        )

    async def test_follow_up_messages(self) -> None:
        queue = [[{"role": "user", "content": "follow up", "timestamp": 0}]]
        context = {"systemPrompt": "", "messages": [], "tools": []}
        responses = [assistant_message("first"), assistant_message("second")]

        async def get_follow_up_messages():
            return queue.pop(0) if queue else []

        _, messages = await run_loop_to_end(
            [user_message("run")],
            context,
            config(getFollowUpMessages=get_follow_up_messages),
            lambda _m, _c, _o: stream_from_message(responses.pop(0)),
        )
        self.assertEqual(
            [message["role"] for message in messages],
            ["user", "assistant", "user", "assistant"],
        )

    async def test_execution_mode_forces_sequential(self) -> None:
        started = []

        def make_execute(name, delay):
            async def execute(tool_call_id, params, signal=None, on_update=None):
                started.append(name)
                await asyncio.sleep(delay)
                return agent_tool_result([{"type": "text", "text": name}], None)

            return execute

        context = {
            "systemPrompt": "",
            "messages": [],
            "tools": [
                AgentToolDefinition(
                    name="sequential",
                    parameters={"type": "object", "properties": {}},
                    execute=make_execute("sequential", 0.01),
                    execution_mode="sequential",
                ),
                AgentToolDefinition(
                    name="parallel",
                    parameters={"type": "object", "properties": {}},
                    execute=make_execute("parallel", 0.01),
                ),
            ],
        }
        responses = [
            assistant_message(
                "",
                content=[
                    tool_call("call-1", "sequential", {}),
                    tool_call("call-2", "parallel", {}),
                ],
                stop_reason="toolUse",
            ),
            assistant_message("done"),
        ]
        _, messages = await run_loop_to_end(
            [user_message("run")],
            context,
            config(),
            lambda _m, _c, _o: stream_from_message(responses.pop(0)),
        )
        results = [
            message for message in messages if message.get("role") == "toolResult"
        ]
        self.assertEqual(
            [message["toolName"] for message in results], ["sequential", "parallel"]
        )

    async def test_prepare_next_turn_snapshot(self) -> None:
        replacement = {
            "systemPrompt": "replaced",
            "messages": [user_message("replacement")],
            "tools": [],
        }
        new_model = model(id="replacement-model")
        calls = []

        async def prepare_next_turn(turn_context):
            if calls:
                return None
            calls.append(turn_context)
            return {"context": replacement, "model": new_model, "thinkingLevel": "high"}

        context = {
            "systemPrompt": "original",
            "messages": [],
            "tools": [text_tool("echo", "echoed")],
        }
        responses = [
            assistant_message(
                "", content=[tool_call("call-1", "echo", {})], stop_reason="toolUse"
            ),
            assistant_message("done"),
        ]
        seen = []

        def stream_fn(_model, llm_context, options):
            seen.append(
                (
                    llm_context["systemPrompt"],
                    [message_text(message) for message in llm_context["messages"]],
                    options.get("reasoning"),
                )
            )
            return stream_from_message(responses.pop(0))

        await run_loop_to_end(
            [user_message("first")],
            context,
            config(prepareNextTurn=prepare_next_turn),
            stream_fn,
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(seen[0][0], "original")
        self.assertEqual(seen[1][0], "replaced")
        # The snapshot context replaces the conversation for the next LLM call.
        self.assertEqual(seen[1][1], ["replacement"])
        self.assertEqual(seen[1][2], "high")

    async def test_stop_after_current_turn(self) -> None:
        stopped = []

        async def should_stop_after_turn(context):
            stopped.append(context["message"]["content"])
            return True

        context = {
            "systemPrompt": "",
            "messages": [],
            "tools": [text_tool("echo", "echoed")],
        }
        responses = [
            assistant_message(
                "", content=[tool_call("call-1", "echo", {})], stop_reason="toolUse"
            )
        ]
        events, messages = await run_loop_to_end(
            [user_message("run")],
            context,
            config(shouldStopAfterTurn=should_stop_after_turn),
            lambda _m, _c, _o: stream_from_message(responses.pop(0)),
        )
        self.assertEqual(len(stopped), 1)
        self.assertEqual(
            [message["role"] for message in messages],
            ["user", "assistant", "toolResult"],
        )
        self.assertEqual(events[-1]["type"], "agent_end")

    async def test_terminate_when_all_tool_results_terminate(self) -> None:
        context = {
            "systemPrompt": "",
            "messages": [],
            "tools": [
                text_tool("a", "a", terminate=True),
                text_tool("b", "b", terminate=True),
            ],
        }
        responses = [
            assistant_message(
                "",
                content=[tool_call("call-1", "a", {}), tool_call("call-2", "b", {})],
                stop_reason="toolUse",
            )
        ]
        _, messages = await run_loop_to_end(
            [user_message("run")],
            context,
            config(),
            lambda _m, _c, _o: stream_from_message(responses.pop(0)),
        )
        self.assertEqual(
            [message["role"] for message in messages],
            ["user", "assistant", "toolResult", "toolResult"],
        )

    async def test_continue_when_not_all_terminate(self) -> None:
        context = {
            "systemPrompt": "",
            "messages": [],
            "tools": [
                text_tool("a", "a", terminate=True),
                text_tool("b", "b", terminate=False),
            ],
        }
        responses = [
            assistant_message(
                "",
                content=[tool_call("call-1", "a", {}), tool_call("call-2", "b", {})],
                stop_reason="toolUse",
            ),
            assistant_message("done"),
        ]
        _, messages = await run_loop_to_end(
            [user_message("run")],
            context,
            config(),
            lambda _m, _c, _o: stream_from_message(responses.pop(0)),
        )
        self.assertEqual(
            [message["role"] for message in messages],
            ["user", "assistant", "toolResult", "toolResult", "assistant"],
        )

    async def test_after_tool_call_can_terminate_and_override(self) -> None:
        async def after_tool_call(context, signal=None):
            return {
                "content": [{"type": "text", "text": "overridden"}],
                "isError": True,
                "terminate": True,
            }

        context = {
            "systemPrompt": "",
            "messages": [],
            "tools": [text_tool("echo", "echoed")],
        }
        responses = [
            assistant_message(
                "", content=[tool_call("call-1", "echo", {})], stop_reason="toolUse"
            )
        ]
        events, messages = await run_loop_to_end(
            [user_message("run")],
            context,
            config(afterToolCall=after_tool_call),
            lambda _m, _c, _o: stream_from_message(responses.pop(0)),
        )
        result = messages[2]
        self.assertEqual(result["content"][0]["text"], "overridden")
        self.assertTrue(result["isError"])
        self.assertEqual(events[-1]["type"], "agent_end")

    async def test_truncated_message_does_not_execute_tool_calls(self) -> None:
        executed: list[object] = []

        async def execute(tool_call_id, params, signal=None, on_update=None):
            executed.append(params)
            return agent_tool_result([{"type": "text", "text": "written"}], None)

        tool = AgentToolDefinition(name="write", execute=execute)
        context = {"systemPrompt": "", "messages": [], "tools": [tool]}
        responses = [
            assistant_message(
                "",
                content=[tool_call("call-1", "write", {"path": "a.txt"})],
                stop_reason="length",
            ),
            assistant_message("done"),
        ]

        _events, messages = await run_loop_to_end(
            [user_message("run")],
            context,
            config(),
            lambda _m, _c, _o: stream_from_message(responses.pop(0)),
        )
        self.assertEqual(executed, [])
        results = [
            message for message in messages if message.get("role") == "toolResult"
        ]
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["isError"])
        self.assertIn("output token limit", results[0]["content"][0]["text"])

    async def test_stop_reason_error_ends_run(self) -> None:
        context = {"systemPrompt": "", "messages": [], "tools": []}
        events, messages = await run_loop_to_end(
            [user_message("run")],
            context,
            config(),
            lambda _m, _c, _o: stream_from_message(
                assistant_message("", stop_reason="error", error_message="boom")
            ),
        )
        self.assertEqual(
            [message["role"] for message in messages], ["user", "assistant"]
        )
        self.assertEqual(events[-2]["type"], "turn_end")
        self.assertEqual(events[-1]["type"], "agent_end")

    async def test_agent_loop_continue(self) -> None:
        context = {"systemPrompt": "", "messages": [user_message("hello")], "tools": []}
        events = []

        async def emit(event):
            events.append(event)

        messages = await run_agent_loop_continue(
            context,
            config(),
            emit,
            None,
            lambda _m, _c, _o: stream_from_message(assistant_message("hi")),
        )
        self.assertEqual([message["role"] for message in messages], ["assistant"])
        self.assertNotIn(
            "message_start_message_user",
            [f"{e['type']}_{e.get('message', {}).get('role', '')}" for e in events],
        )

    async def test_agent_loop_continue_validations(self) -> None:
        async def emit(_event):
            pass

        with self.assertRaises(ValueError):
            await run_agent_loop_continue(
                {"systemPrompt": "", "messages": [], "tools": []}, config(), emit
            )
        with self.assertRaises(ValueError):
            await run_agent_loop_continue(
                {
                    "systemPrompt": "",
                    "messages": [assistant_message("x")],
                    "tools": [],
                },
                config(),
                emit,
            )


class ToolStreamingAndAbortTest(unittest.IsolatedAsyncioTestCase):
    async def test_tool_updates_stream_before_tool_completes(self) -> None:
        update_seen = asyncio.Event()

        async def execute(tool_call_id, params, signal=None, on_update=None):
            if on_update is not None:
                on_update(
                    agent_tool_result([{"type": "text", "text": "partial"}], None)
                )
            # 旧实现会在工具返回后才补发更新事件，这里会超时。
            await asyncio.wait_for(update_seen.wait(), timeout=2.0)
            return agent_tool_result([{"type": "text", "text": "done"}], None)

        tool = AgentToolDefinition(name="stream", execute=execute)
        context = {"systemPrompt": "", "messages": [], "tools": [tool]}
        responses = [
            assistant_message(
                "",
                content=[tool_call("call-1", "stream", {})],
                stop_reason="toolUse",
            ),
            assistant_message("done"),
        ]
        events = []

        async def emit(event):
            events.append(event)
            if event["type"] == "tool_execution_update":
                update_seen.set()

        messages = await run_agent_loop(
            [user_message("run")],
            context,
            config(),
            emit,
            None,
            lambda _m, _c, _o: stream_from_message(responses.pop(0)),
        )
        results = [m for m in messages if m.get("role") == "toolResult"]
        self.assertEqual(results[0]["content"][0]["text"], "done")
        self.assertIn("tool_execution_update", [event["type"] for event in events])

    async def test_tool_result_records_duration_usage_and_is_error(self) -> None:
        usage = empty_usage()
        usage["input"] = 7

        async def execute(tool_call_id, params, signal=None, on_update=None):
            result = agent_tool_result(
                [{"type": "text", "text": "reported failure"}],
                None,
            )
            result["usage"] = usage
            result["isError"] = True
            return result

        tool = AgentToolDefinition(name="reporter", execute=execute)
        context = {"systemPrompt": "", "messages": [], "tools": [tool]}
        responses = [
            assistant_message(
                "",
                content=[tool_call("call-1", "reporter", {})],
                stop_reason="toolUse",
            ),
            assistant_message("done"),
        ]
        events = []
        messages = await run_agent_loop(
            [user_message("run")],
            context,
            config(),
            lambda event: events.append(event),
            None,
            lambda _m, _c, _o: stream_from_message(responses.pop(0)),
        )
        result = next(m for m in messages if m.get("role") == "toolResult")
        self.assertTrue(result["isError"])
        self.assertEqual(result["usage"]["input"], 7)
        self.assertGreaterEqual(result["durationMs"], 0)
        end_event = next(
            event for event in events if event["type"] == "tool_execution_end"
        )
        self.assertGreaterEqual(end_event["durationMs"], 0)

    async def test_abort_mid_sequential_batch_fills_tool_results(self) -> None:
        controller = AbortController()
        executed = []

        async def execute(tool_call_id, params, signal=None, on_update=None):
            executed.append(tool_call_id)
            controller.abort()
            return agent_tool_result(
                [{"type": "text", "text": "aborted mid-run"}], None
            )

        tools = [
            AgentToolDefinition(name="first", execute=execute),
            AgentToolDefinition(name="second", execute=execute),
        ]
        context = {"systemPrompt": "", "messages": [], "tools": tools}
        response = assistant_message(
            "",
            content=[
                tool_call("call-1", "first", {}),
                tool_call("call-2", "second", {}),
            ],
            stop_reason="toolUse",
        )
        messages = await run_agent_loop(
            [user_message("run")],
            context,
            config(toolExecution="sequential"),
            lambda _event: None,
            controller.signal,
            lambda _m, _c, _o: stream_from_message(response),
        )
        results = [m for m in messages if m.get("role") == "toolResult"]
        self.assertEqual([m["toolName"] for m in results], ["first", "second"])
        self.assertFalse(results[0]["isError"])
        self.assertTrue(results[1]["isError"])
        self.assertIn("Operation aborted", results[1]["content"][0]["text"])

    async def test_abort_during_preparation_skips_prepared_parallel_tools(self) -> None:
        controller = AbortController()
        executed: list[str] = []

        async def execute(tool_call_id, params, signal=None, on_update=None):
            executed.append(tool_call_id)
            return agent_tool_result([{"type": "text", "text": "ran"}], None)

        async def before_tool_call(context, signal=None):
            if context["toolCall"]["name"] == "second":
                controller.abort()
            return

        tools = [
            AgentToolDefinition(name="first", execute=execute),
            AgentToolDefinition(name="second", execute=execute),
        ]
        context = {"systemPrompt": "", "messages": [], "tools": tools}
        response = assistant_message(
            "",
            content=[
                tool_call("call-1", "first", {}),
                tool_call("call-2", "second", {}),
            ],
            stop_reason="toolUse",
        )
        messages = await run_agent_loop(
            [user_message("run")],
            context,
            config(beforeToolCall=before_tool_call),
            lambda _event: None,
            controller.signal,
            lambda _m, _c, _o: stream_from_message(response),
        )
        # first 已通过准备阶段，但真正启动前发现中止，不得执行。
        self.assertEqual(executed, [])
        results = [m for m in messages if m.get("role") == "toolResult"]
        self.assertEqual([m["toolName"] for m in results], ["first", "second"])
        self.assertTrue(all(m["isError"] for m in results))

    async def test_pre_aborted_parallel_batch_still_reports_all_calls(self) -> None:
        controller = AbortController()
        controller.abort()

        async def execute(tool_call_id, params, signal=None, on_update=None):
            raise AssertionError("tool must not execute after abort")

        tools = [
            AgentToolDefinition(name="first", execute=execute),
            AgentToolDefinition(name="second", execute=execute),
        ]
        context = {"systemPrompt": "", "messages": [], "tools": tools}
        response = assistant_message(
            "",
            content=[
                tool_call("call-1", "first", {}),
                tool_call("call-2", "second", {}),
            ],
            stop_reason="toolUse",
        )
        messages = await run_agent_loop(
            [user_message("run")],
            context,
            config(),
            lambda _event: None,
            controller.signal,
            lambda _m, _c, _o: stream_from_message(response),
        )
        results = [m for m in messages if m.get("role") == "toolResult"]
        self.assertEqual([m["toolName"] for m in results], ["first", "second"])
        self.assertTrue(all(m["isError"] for m in results))


if __name__ == "__main__":
    unittest.main()

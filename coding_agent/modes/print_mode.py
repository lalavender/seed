"""打印（单次执行）模式。"""

import asyncio
import signal as signal_module
import sys
from collections.abc import Callable
from typing import Any, Literal, TypedDict, cast

from ai.types import AssistantMessage, ImageContent

from ..core.agent_session_runtime import AgentSessionRuntime
from ..core.output_guard import flush_raw_stdout, write_raw_stdout
from ..utils.shell import kill_tracked_detached_children
from .rpc.jsonl import serialize_json_line


class PrintModeOptions(TypedDict, total=False):
    """Options for print mode."""

    mode: Literal["text", "json"]
    """Output mode: "text" for final response only, "json" for all events."""

    messages: list[str]
    """Array of additional prompts to send after initialMessage."""

    initialMessage: str | None
    """First message to send (may contain @file content)."""

    initialImages: list[ImageContent] | None
    """Images to attach to the initial message."""


async def run_print_mode(
    runtime_host: AgentSessionRuntime, options: PrintModeOptions
) -> int:
    """Run in print (single-shot) mode.

    Sends prompts to the agent and outputs the result.
    """
    mode = options.get("mode")
    messages = options.get("messages") or []
    initial_message = options.get("initialMessage")
    initial_images = options.get("initialImages")

    exit_code = 0
    session = runtime_host.session
    unsubscribe: Callable[[], None] | None = None
    disposed = False
    signal_cleanup_handlers: list[Callable[[], None]] = []

    loop = asyncio.get_running_loop()

    async def dispose_runtime() -> None:
        nonlocal disposed
        if disposed:
            return
        disposed = True
        if unsubscribe is not None:
            unsubscribe()
        await runtime_host.dispose()

    def register_signal_handlers() -> None:
        signals: list[str] = ["SIGTERM"]
        if sys.platform != "win32":
            signals.append("SIGHUP")

        for signal_name in signals:
            signal_number = getattr(signal_module, signal_name)

            def handler(
                signum: int, frame: Any, _signal_name: str = signal_name
            ) -> None:
                kill_tracked_detached_children()

                async def dispose_and_exit() -> None:
                    try:
                        await dispose_runtime()
                    finally:
                        sys.exit(129 if _signal_name == "SIGHUP" else 143)

                loop.call_soon_threadsafe(lambda: loop.create_task(dispose_and_exit()))

            try:
                previous = signal_module.getsignal(signal_number)
                signal_module.signal(signal_number, handler)
            except ValueError:
                # Not the main thread: Python cannot own signal handlers here.
                continue

            def restore_signal(
                _signal_number: int = signal_number,
                _previous: Any = previous,
            ) -> None:
                signal_module.signal(_signal_number, _previous)

            signal_cleanup_handlers.append(restore_signal)

    async def rebind_session() -> None:
        nonlocal session, unsubscribe
        session = runtime_host.session

        async def wait_for_idle() -> None:
            await session.agent.wait_for_idle()

        async def new_session(
            new_session_options: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            return await runtime_host.new_session(new_session_options)

        async def fork(
            entry_id: str, fork_options: dict[str, Any] | None = None
        ) -> dict[str, bool]:
            result = await runtime_host.fork(entry_id, fork_options)
            return {"cancelled": result["cancelled"]}

        async def navigate_tree(
            target_id: str, navigate_options: dict[str, Any] | None = None
        ) -> dict[str, bool]:
            navigate_options = navigate_options or {}
            result = await session.navigateTree(
                target_id,
                {
                    "summarize": navigate_options.get("summarize"),
                    "customInstructions": navigate_options.get("customInstructions"),
                    "replaceInstructions": navigate_options.get("replaceInstructions"),
                    "label": navigate_options.get("label"),
                },
            )
            return {"cancelled": result["cancelled"]}

        async def switch_session(
            session_path: str, switch_options: dict[str, Any] | None = None
        ) -> dict[str, bool]:
            return await runtime_host.switch_session(session_path, switch_options)

        async def reload() -> None:
            await session.reload()

        def on_error(err: Any) -> None:
            print(
                f"Extension error ({err.get('extensionPath')}): {err.get('error')}",
                file=sys.stderr,
            )

        await session.bindExtensions(
            {
                "mode": "json" if mode == "json" else "print",
                "commandContextActions": {
                    "waitForIdle": wait_for_idle,
                    "newSession": new_session,
                    "fork": fork,
                    "navigateTree": navigate_tree,
                    "switchSession": switch_session,
                    "reload": reload,
                },
                "onError": on_error,
            }
        )

        if unsubscribe is not None:
            unsubscribe()

        def on_session_event(event: Any) -> None:
            if mode == "json":
                write_raw_stdout(serialize_json_line(event))

        unsubscribe = session.subscribe(on_session_event)

    async def set_rebind_session_callback(*_args: Any) -> None:
        await rebind_session()

    register_signal_handlers()

    runtime_host.set_rebind_session(set_rebind_session_callback)

    try:
        if mode == "json":
            header = session.sessionManager.get_header()
            if header:
                write_raw_stdout(serialize_json_line(header))

        await rebind_session()

        if initial_message:
            if initial_images is not None:
                await session.prompt(initial_message, {"images": initial_images})
            else:
                await session.prompt(initial_message)

        for message in messages:
            await session.prompt(message)

        if mode == "text":
            state = session.state
            last_message = state.messages[-1] if state.messages else None

            if last_message is not None and last_message.get("role") == "assistant":
                assistant_msg = cast("AssistantMessage", last_message)
                stop_reason = assistant_msg.get("stopReason")
                if stop_reason == "error" or stop_reason == "aborted":
                    print(
                        assistant_msg.get("errorMessage") or f"Request {stop_reason}",
                        file=sys.stderr,
                    )
                    exit_code = 1
                else:
                    for content in assistant_msg.get("content") or []:
                        if content.get("type") == "text":
                            write_raw_stdout(f"{content.get('text')}\n")

        return exit_code
    except Exception as error:  # noqa: BLE001 - 顶层错误直接打印并返回非零退出码
        print(str(error), file=sys.stderr)
        return 1
    finally:
        for cleanup in signal_cleanup_handlers:
            cleanup()
        await dispose_runtime()
        await flush_raw_stdout()

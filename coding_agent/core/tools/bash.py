"""Bash command execution with streaming output.

Deviation: the child process is an :mod:`asyncio` subprocess (stdout/stderr are
pumped into ``on_data``); the TUI helpers (``truncate_to_visual_lines``,
keybinding hints, theme) come from modules other groups port and are imported
lazily.
"""

import asyncio
import builtins
import os
import sys
import time
from typing import TYPE_CHECKING, Any, TypedDict

from ui.tui import Container, Text, truncate_to_width

from ...utils.shell import (
    get_shell_config,
    get_shell_env,
    kill_process_tree,
    track_detached_child_pid,
    untrack_detached_child_pid,
)
from .output_accumulator import OutputAccumulator, OutputSnapshot
from .render_utils import coerce_str, get_field, get_text_output, invalid_arg_text
from .tool_definition_wrapper import wrap_tool_definition
from .truncate import (
    DEFAULT_MAX_BYTES,
    DEFAULT_MAX_LINES,
    TruncationResult,
    format_size,
)

if TYPE_CHECKING:
    from coding_agent.core.extensions.types import (
        ToolDefinition,
        ToolRenderContext,
        ToolRenderResultOptions,
    )

BASH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "command": {"type": "string", "description": "Bash command to execute"},
        "timeout": {
            "type": "number",
            "description": "Timeout in seconds (optional, no default timeout)",
        },
    },
    "required": ["command"],
}


class BashToolInput(TypedDict, total=False):
    command: str
    timeout: int


class BashToolDetails(TypedDict, total=False):
    truncation: TruncationResult
    fullOutputPath: str


class BashOperations(TypedDict, total=False):
    """Pluggable operations for the bash tool (override for remote execution)."""

    exec: Any


class BashSpawnContext(TypedDict):
    command: str
    cwd: str
    env: dict[str, str]


BashSpawnHook = Any


def create_local_bash_operations(
    options: dict[str, Any] | None = None,
) -> BashOperations:
    """Bash operations using seed's built-in local shell execution backend."""
    shell_path = (options or {}).get("shell_path")

    async def exec_(
        command: str,
        cwd: str,
        exec_options: dict[str, Any],
    ) -> dict[str, Any]:
        on_data = exec_options["onData"]
        signal = exec_options.get("signal")
        timeout = exec_options.get("timeout")
        env = exec_options.get("env")
        shell_config = get_shell_config(shell_path)
        if not os.path.exists(cwd):
            raise RuntimeError(
                f"Working directory does not exist: {cwd}\nCannot execute bash commands."
            )
        if signal is not None and getattr(signal, "aborted", False):
            raise RuntimeError("aborted")

        command_from_stdin = shell_config.get("commandTransport") == "stdin"
        shell_args = list(shell_config.get("args", []))
        argv = shell_args if command_from_stdin else [*shell_args, command]
        proc = await asyncio.create_subprocess_exec(
            shell_config["shell"],
            *argv,
            cwd=cwd,
            env=env if env is not None else get_shell_env(),
            stdin=asyncio.subprocess.PIPE
            if command_from_stdin
            else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=sys.platform != "win32",
        )
        if command_from_stdin and proc.stdin is not None:
            proc.stdin.write(command.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()
        if proc.pid:
            track_detached_child_pid(proc.pid)

        timed_out = False
        timeout_handle: asyncio.TimerHandle | None = None

        def on_abort() -> None:
            if proc.pid:
                kill_process_tree(proc.pid)

        async def pump(stream: Any) -> None:
            while True:
                chunk = await stream.read(8192)
                if not chunk:
                    return
                on_data(chunk)

        try:
            # Set timeout if provided.
            if timeout is not None and timeout > 0:
                loop = asyncio.get_running_loop()

                def handle_timeout() -> None:
                    nonlocal timed_out
                    timed_out = True
                    if proc.pid:
                        kill_process_tree(proc.pid)

                timeout_handle = loop.call_later(timeout, handle_timeout)
            # Handle abort signal by killing the entire process tree.
            if signal is not None:
                if getattr(signal, "aborted", False):
                    on_abort()
                else:
                    signal.add_event_listener("abort", on_abort, once=True)
            await asyncio.gather(pump(proc.stdout), pump(proc.stderr))
            exit_code = await proc.wait()
            if signal is not None and getattr(signal, "aborted", False):
                raise RuntimeError("aborted")
            if timed_out:
                raise RuntimeError(f"timeout:{timeout}")
            return {"exitCode": None if exit_code < 0 else exit_code}
        finally:
            if proc.pid:
                untrack_detached_child_pid(proc.pid)
            if timeout_handle is not None:
                timeout_handle.cancel()
            if signal is not None:
                signal.remove_event_listener("abort", on_abort)

    return BashOperations(exec=exec_)


class BashToolOptions(TypedDict, total=False):
    operations: BashOperations
    command_prefix: str
    shell_path: str
    spawn_hook: BashSpawnHook


def resolve_spawn_context(
    command: str, cwd: str, spawn_hook: BashSpawnHook = None
) -> BashSpawnContext:
    base_context = BashSpawnContext(command=command, cwd=cwd, env=dict(get_shell_env()))
    return spawn_hook(base_context) if spawn_hook else base_context


BASH_PREVIEW_LINES = 5
BASH_UPDATE_THROTTLE_MS = 100


class BashRenderState(TypedDict, total=False):
    """渲染器状态：``startedAt`` / ``ended_at`` / ``interval`` 等。"""

    startedAt: float
    ended_at: float | None
    interval: Any
    updateDirty: bool
    lastUpdateAt: float
    updateTimer: Any


class BashResultRenderState(TypedDict, total=False):
    """bash 结果组件的缓存渲染状态。"""

    cachedWidth: int | None
    cached_lines: list[str] | None
    cachedSkipped: int | None


def format_duration(ms: float) -> str:
    return f"{ms / 1000:.1f}s"


def format_bash_call(args: Any) -> str:
    from coding_agent.modes.interactive.theme.theme import theme

    command = coerce_str(get_field(args, "command"))
    timeout = get_field(args, "timeout")
    timeout_suffix = theme.fg("muted", f" (timeout {timeout}s)") if timeout else ""
    command_display = (
        invalid_arg_text(theme)
        if command is None
        else (command or theme.fg("toolOutput", "..."))
    )
    return theme.fg("toolTitle", theme.bold(f"$ {command_display}")) + timeout_suffix


class _PreviewLineComponent:
    """Component whose render() shows the truncated preview and expand hint."""

    def __init__(self, state: BashResultRenderState, styled_output: str) -> None:
        self._state = state
        self._styled_output = styled_output

    def render(self, width: int) -> list[str]:
        from coding_agent.modes.interactive.components.keybinding_hints import (
            expand_hint,
        )
        from coding_agent.modes.interactive.components.visual_truncate import (
            truncate_to_visual_lines,
        )
        from coding_agent.modes.interactive.theme.theme import theme

        state = self._state
        if state.get("cached_lines") is None or state.get("cachedWidth") != width:
            preview = truncate_to_visual_lines(
                self._styled_output, BASH_PREVIEW_LINES, width
            )
            state["cached_lines"] = preview["visualLines"]
            state["cachedSkipped"] = preview["skipped_count"]
            state["cachedWidth"] = width
        cached_lines = state.get("cached_lines") or []
        if (state.get("cachedSkipped") or 0) > 0:
            hint = (
                theme.fg("muted", f"... ({state['cachedSkipped']} earlier lines,")
                + " "
                + expand_hint("to expand")
                + theme.fg("muted", ")")
            )
            return ["", truncate_to_width(hint, width, "..."), *cached_lines]
        return ["", *cached_lines]

    def invalidate(self) -> None:
        self._state["cachedWidth"] = None
        self._state["cached_lines"] = None
        self._state["cachedSkipped"] = None


class BashResultRenderComponent(Container):
    def __init__(self) -> None:
        super().__init__()
        self.state = BashResultRenderState(
            cachedWidth=None,
            cached_lines=None,
            cachedSkipped=None,
        )


def rebuild_bash_result_render_component(
    component: BashResultRenderComponent,
    result: dict[str, Any],
    options: ToolRenderResultOptions,
    show_images: bool,
    started_at: float | None,
    ended_at: float | None,
) -> None:
    from coding_agent.modes.interactive.theme.theme import theme

    state = component.state
    component.clear()

    output = get_text_output(result, show_images).strip()
    truncation = get_field(get_field(result, "details"), "truncation")
    full_output_path = get_field(get_field(result, "details"), "fullOutputPath")
    if (
        not get_field(options, "isPartial")
        and truncation
        and truncation.get("truncated")
        and full_output_path
        and output.endswith("]")
    ):
        footer_start = output.rfind("\n\n[")
        if footer_start != -1 and full_output_path in output[footer_start:]:
            output = output[:footer_start].rstrip()

    if output:
        styled_output = "\n".join(
            theme.fg("toolOutput", line) for line in output.split("\n")
        )

        if get_field(options, "expanded"):
            component.add_child(Text(f"\n{styled_output}", 0, 0))
        else:
            component.add_child(_PreviewLineComponent(state, styled_output))

    if (truncation and truncation.get("truncated")) or full_output_path:
        warnings: list[str] = []
        if full_output_path:
            warnings.append(f"Full output: {full_output_path}")
        if truncation and truncation.get("truncated"):
            if truncation.get("truncatedBy") == "lines":
                warnings.append(
                    f"Truncated: showing {truncation['outputLines']} of {truncation['totalLines']} lines"
                )
            else:
                warnings.append(
                    f"Truncated: {truncation['outputLines']} lines shown "
                    f"({format_size(truncation.get('maxBytes') or DEFAULT_MAX_BYTES)} limit)"
                )
        warning_text = ". ".join(warnings)
        component.add_child(Text(f"\n{theme.fg('warning', f'[{warning_text}]')}", 0, 0))

    if started_at is not None:
        label = "Elapsed" if get_field(options, "isPartial") else "Took"
        end_time = ended_at if ended_at is not None else time.time() * 1000
        component.add_child(
            Text(
                f"\n{theme.fg('muted', f'{label} {format_duration(end_time - started_at)}')}",
                0,
                0,
            )
        )


def create_bash_tool_definition(
    cwd: str, options: BashToolOptions | None = None
) -> ToolDefinition:
    options = options or {}
    ops = options.get("operations") or create_local_bash_operations(
        {"shell_path": options.get("shell_path")}
    )
    command_prefix = options.get("command_prefix")
    spawn_hook = options.get("spawn_hook")

    async def execute(
        _tool_call_id: str,
        params: dict[str, Any],
        signal: Any = None,
        on_update: Any = None,
        _ctx: Any = None,
    ) -> dict[str, Any]:
        command = params["command"]
        timeout = params.get("timeout")
        resolved_command = f"{command_prefix}\n{command}" if command_prefix else command
        spawn_context = resolve_spawn_context(resolved_command, cwd, spawn_hook)
        output = OutputAccumulator({"tempFilePrefix": "seed-bash"})
        state: dict[str, Any] = {
            "acceptingOutput": True,
            "updateTimer": None,
            "updateDirty": False,
            "lastUpdateAt": 0.0,
        }
        loop = asyncio.get_running_loop()

        def emit_output_update() -> None:
            if not on_update or not state["updateDirty"]:
                return
            state["updateDirty"] = False
            state["lastUpdateAt"] = time.time() * 1000
            snapshot = output.snapshot({"persistIfTruncated": True})
            on_update(
                {
                    "content": [{"type": "text", "text": snapshot["content"] or ""}],
                    "details": {
                        "truncation": snapshot["truncation"]
                        if snapshot["truncation"].get("truncated")
                        else None,
                        "fullOutputPath": snapshot.get("fullOutputPath"),
                    },
                }
            )

        def clear_update_timer() -> None:
            if state["updateTimer"] is not None:
                state["updateTimer"].cancel()
                state["updateTimer"] = None

        def schedule_output_update() -> None:
            if not on_update:
                return
            state["updateDirty"] = True
            delay = BASH_UPDATE_THROTTLE_MS - (
                time.time() * 1000 - state["lastUpdateAt"]
            )
            if delay <= 0:
                clear_update_timer()
                emit_output_update()
                return
            if state["updateTimer"] is None:

                def fire() -> None:
                    state["updateTimer"] = None
                    emit_output_update()

                state["updateTimer"] = loop.call_later(delay / 1000, fire)

        if on_update:
            on_update({"content": [], "details": None})

        def handle_data(data: bytes) -> None:
            if not state["acceptingOutput"]:
                return
            output.append(data)
            schedule_output_update()

        async def finish_output() -> OutputSnapshot:
            state["acceptingOutput"] = False
            output.finish()
            clear_update_timer()
            emit_output_update()
            snapshot = output.snapshot({"persistIfTruncated": True})
            await output.close_temp_file()
            return snapshot

        def format_output(
            snapshot: OutputSnapshot, empty_text: str = "(no output)"
        ) -> dict[str, Any]:
            truncation = snapshot["truncation"]
            text = snapshot["content"] or empty_text
            details: BashToolDetails | None = None
            if truncation.get("truncated"):
                full_output_path = snapshot.get("fullOutputPath")
                details = BashToolDetails(truncation=truncation)
                if full_output_path:
                    details["fullOutputPath"] = full_output_path
                start_line = truncation["totalLines"] - truncation["outputLines"] + 1
                end_line = truncation["totalLines"]
                if truncation.get("lastLinePartial"):
                    last_line_size = format_size(output.get_last_line_bytes())
                    text += (
                        f"\n\n[Showing last {format_size(truncation['outputBytes'])} of line {end_line} "
                        f"(line is {last_line_size}). Full output: {snapshot.get('full_output_path')}]"
                    )
                elif truncation.get("truncatedBy") == "lines":
                    text += (
                        f"\n\n[Showing lines {start_line}-{end_line} of {truncation['totalLines']}. "
                        f"Full output: {snapshot.get('full_output_path')}]"
                    )
                else:
                    text += (
                        f"\n\n[Showing lines {start_line}-{end_line} of {truncation['totalLines']} "
                        f"({format_size(DEFAULT_MAX_BYTES)} limit). Full output: {snapshot.get('full_output_path')}]"
                    )
            return {"text": text, "details": details}

        def append_status(text: str, status: str) -> str:
            return f"{text}\n\n{status}" if text else status

        try:
            exit_code: int | None
            try:
                result = await ops["exec"](
                    spawn_context["command"],
                    spawn_context["cwd"],
                    {
                        "onData": handle_data,
                        "signal": signal,
                        "timeout": timeout,
                        "env": spawn_context["env"],
                    },
                )
                exit_code = result["exitCode"]
            except Exception as err:
                snapshot = await finish_output()
                text = format_output(snapshot, "")["text"]
                message = builtins.str(err)
                if message == "aborted":
                    raise RuntimeError(append_status(text, "Command aborted")) from err
                if message.startswith("timeout:"):
                    timeout_secs = message.split(":", 1)[1]
                    raise RuntimeError(
                        append_status(
                            text, f"Command timed out after {timeout_secs} seconds"
                        )
                    ) from err
                raise

            snapshot = await finish_output()
            formatted = format_output(snapshot)
            output_text = formatted["text"]
            details = formatted["details"]
            if exit_code != 0 and exit_code is not None:
                raise RuntimeError(
                    append_status(output_text, f"Command exited with code {exit_code}")
                )
            return {
                "content": [{"type": "text", "text": output_text}],
                "details": details,
            }
        finally:
            clear_update_timer()

    def render_call(args: Any, _theme: Any, context: ToolRenderContext) -> Text:
        state = get_field(context, "state")
        if state is None:
            state = BashRenderState()
        if get_field(context, "executionStarted") and state.get("startedAt") is None:
            state["startedAt"] = time.time() * 1000
            state["ended_at"] = None
        text = get_field(context, "lastComponent")
        if text is None:
            text = Text("", 0, 0)
        text.set_text(format_bash_call(args))
        return text

    def render_result(
        result: dict[str, Any],
        options: ToolRenderResultOptions,
        _theme: Any,
        context: ToolRenderContext,
    ) -> BashResultRenderComponent:
        state = get_field(context, "state")
        if state is None:
            state = BashRenderState()
        if (
            state.get("startedAt") is not None
            and get_field(options, "isPartial")
            and not state.get("interval")
        ):
            loop = asyncio.get_running_loop()

            def tick() -> None:
                if not state.get("interval"):
                    return
                get_field(context, "invalidate")()
                state["interval"] = loop.call_later(1.0, tick)

            state["interval"] = loop.call_later(1.0, tick)
        if not get_field(options, "isPartial") or get_field(context, "isError"):
            if state.get("ended_at") is None:
                state["ended_at"] = time.time() * 1000
            if state.get("interval"):
                state["interval"].cancel()
                state["interval"] = None
        component = get_field(context, "lastComponent")
        if not isinstance(component, BashResultRenderComponent):
            component = BashResultRenderComponent()
        rebuild_bash_result_render_component(
            component,
            result,
            options,
            get_field(context, "show_images"),
            state.get("startedAt"),
            state.get("ended_at"),
        )
        component.invalidate()
        return component

    return {
        "name": "bash",
        "label": "bash",
        "description": (
            "Execute a bash command in the current working directory. Returns stdout and stderr. "
            f"Output is truncated to last {DEFAULT_MAX_LINES} lines or {DEFAULT_MAX_BYTES // 1024}KB "
            "(whichever is hit first). If truncated, full output is saved to a temp file. "
            "Optionally provide a timeout in seconds."
        ),
        "promptSnippet": "Execute bash commands (ls, grep, find, etc.)",
        "parameters": BASH_SCHEMA,
        "execute": execute,
        "renderCall": render_call,
        "renderResult": render_result,
    }


def create_bash_tool(cwd: str, options: BashToolOptions | None = None) -> Any:
    return wrap_tool_definition(create_bash_tool_definition(cwd, options))

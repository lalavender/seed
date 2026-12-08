"""bash/进程、事件、消息与提示词运行时。"""

import asyncio
import codecs
import contextlib
import errno
import inspect
import os
import sys
import tempfile
from collections.abc import Awaitable, Callable
from typing import Any, Literal, Protocol, TextIO, TypedDict

from agent.harness.messages import BRANCH_SUMMARY_PREFIX as BRANCH_SUMMARY_PREFIX
from agent.harness.messages import BRANCH_SUMMARY_SUFFIX as BRANCH_SUMMARY_SUFFIX
from agent.harness.messages import (
    COMPACTION_SUMMARY_PREFIX as COMPACTION_SUMMARY_PREFIX,
)
from agent.harness.messages import (
    COMPACTION_SUMMARY_SUFFIX as COMPACTION_SUMMARY_SUFFIX,
)
from agent.harness.messages import bash_execution_to_text as bash_execution_to_text
from agent.harness.messages import convert_to_llm as convert_to_llm
from agent.harness.messages import (
    create_branch_summary_message as create_branch_summary_message,
)
from agent.harness.messages import (
    create_compaction_summary_message as create_compaction_summary_message,
)
from agent.harness.messages import create_custom_message as create_custom_message
from agent.types import BashExecutionMessage as BashExecutionMessage
from agent.types import BranchSummaryMessage as BranchSummaryMessage
from agent.types import CompactionSummaryMessage as CompactionSummaryMessage
from agent.types import CustomMessage as CustomMessage

from ..env import install_telemetry_override, is_truthy_env_flag
from ..utils.shell import sanitize_binary_output
from ..utils.text import strip_ansi
from .tools.support.truncate import DEFAULT_MAX_BYTES, truncate_tail
from .tools.tool_types import (
    BashOperations,
)


class BashExecutorOptions(TypedDict, total=False):
    """Options for the bash executor."""

    onChunk: Any  # callback for streaming output chunks (already sanitized)
    signal: Any  # AbortSignal for cancellation


class BashResult(TypedDict, total=False):
    """Result of a bash execution."""

    output: str
    exitCode: int | None
    cancelled: bool
    truncated: bool
    fullOutputPath: str | None


def _utf16_len(text: str) -> int:
    """JavaScript ``string.length`` (UTF-16 code units)."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


async def execute_bash_with_operations(
    command: str,
    cwd: str,
    operations: BashOperations,
    options: BashExecutorOptions | None = None,
) -> BashResult:
    """Execute a bash command using custom ``BashOperations`` (remote execution)."""
    options = options or {}
    output_chunks: list[str] = []
    max_output_bytes = DEFAULT_MAX_BYTES * 2
    state: dict[str, Any] = {
        "outputBytes": 0,
        "totalBytes": 0,
        "tempFilePath": None,
        "tempFileStream": None,
    }

    def ensure_temp_file() -> None:
        if state["tempFilePath"]:
            return
        file_id = os.urandom(8).hex()
        state["tempFilePath"] = os.path.join(
            tempfile.gettempdir(), f"seed-bash-{file_id}.log"
        )
        state["tempFileStream"] = open(state["tempFilePath"], "wb")  # noqa: SIM115 - closed below
        for chunk in output_chunks:
            state["tempFileStream"].write(chunk.encode("utf-8", "replace"))

    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def on_data(data: bytes) -> None:
        state["totalBytes"] += len(data)

        # Sanitize: strip ANSI, replace binary garbage, normalize newlines
        text = sanitize_binary_output(strip_ansi(decoder.decode(data, False))).replace(
            "\r", ""
        )

        # Start writing to temp file if exceeds threshold
        if state["totalBytes"] > DEFAULT_MAX_BYTES:
            ensure_temp_file()

        if state["tempFileStream"] is not None:
            state["tempFileStream"].write(text.encode("utf-8", "replace"))

        # Keep rolling buffer
        output_chunks.append(text)
        state["outputBytes"] += _utf16_len(text)
        while state["outputBytes"] > max_output_bytes and len(output_chunks) > 1:
            removed = output_chunks.pop(0)
            state["outputBytes"] -= _utf16_len(removed)

        # Stream to callback
        if options.get("onChunk"):
            options["onChunk"](text)

    def close_temp_file() -> None:
        if state["tempFileStream"] is not None:
            state["tempFileStream"].close()
            state["tempFileStream"] = None

    signal = options.get("signal")
    try:
        result = await operations["exec"](
            command,
            cwd,
            {"onData": on_data, "signal": signal},
        )

        text = "".join(output_chunks)
        truncation_result = truncate_tail(text)
        if truncation_result.get("truncated"):
            ensure_temp_file()
        close_temp_file()
        cancelled = (
            bool(getattr(signal, "aborted", False)) if signal is not None else False
        )

        return BashResult(
            output=(truncation_result.get("content") or "")
            if truncation_result.get("truncated")
            else text,
            exitCode=None if cancelled else result.get("exitCode"),
            cancelled=cancelled,
            truncated=truncation_result.get("truncated", False),
            fullOutputPath=state["tempFilePath"],
        )
    except Exception:
        # Check if it was an abort
        if signal is not None and getattr(signal, "aborted", False):
            text = "".join(output_chunks)
            truncation_result = truncate_tail(text)
            if truncation_result.get("truncated"):
                ensure_temp_file()
            close_temp_file()
            return BashResult(
                output=(truncation_result.get("content") or "")
                if truncation_result.get("truncated")
                else text,
                exitCode=None,
                cancelled=True,
                truncated=truncation_result.get("truncated", False),
                fullOutputPath=state["tempFilePath"],
            )

        close_temp_file()
        raise


class ResourceCollision(TypedDict, total=False):
    resourceType: Literal["extension", "skill", "prompt", "theme"]
    name: str
    winnerPath: str
    loserPath: str
    winnerSource: str
    loserSource: str


class ResourceDiagnostic(TypedDict, total=False):
    type: Literal["warning", "error", "collision"]
    message: str
    path: str | None
    collision: ResourceCollision


class EventBus(Protocol):
    def emit(self, channel: str, data: object) -> None: ...

    def on(
        self, channel: str, handler: Callable[[object], object]
    ) -> Callable[[], None]: ...


class EventBusController(EventBus, Protocol):
    def clear(self) -> None: ...


async def _log_errors(channel: str, awaitable: Awaitable[object]) -> None:
    try:
        await awaitable  # type: ignore[misc]
    except Exception as err:  # noqa: BLE001 - mirrors console.error logging
        print(f"Event handler error ({channel}):", err, file=sys.stderr)


def _safe_handler(
    channel: str, handler: Callable[[object], object]
) -> Callable[[object], None]:
    """Wrap a handler so sync errors are logged and awaitables are drained."""

    def safe_handler(data: object) -> None:
        try:
            result = handler(data)
        except Exception as err:  # noqa: BLE001 - mirrors console.error logging
            print(f"Event handler error ({channel}):", err, file=sys.stderr)
            return
        if inspect.isawaitable(result):
            asyncio.ensure_future(_log_errors(channel, result))

    return safe_handler


class _EmitterController:
    """``EventEmitter``-backed controller matching ``create_event_bus()``."""

    def __init__(self) -> None:
        self._handlers: dict[str, list[Callable[[object], None]]] = {}

    def emit(self, channel: str, data: object) -> None:
        for handler in list(self._handlers.get(channel, ())):
            handler(data)

    def on(
        self, channel: str, handler: Callable[[object], object]
    ) -> Callable[[], None]:
        safe_handler = _safe_handler(channel, handler)
        self._handlers.setdefault(channel, []).append(safe_handler)

        def unsubscribe() -> None:
            handlers = self._handlers.get(channel)
            if handlers and safe_handler in handlers:
                handlers.remove(safe_handler)
            if handlers is not None and not handlers:
                self._handlers.pop(channel, None)

        return unsubscribe

    def clear(self) -> None:
        self._handlers.clear()


def create_event_bus() -> EventBusController:
    return _EmitterController()


class ExecOptions(TypedDict, total=False):
    """Options for executing shell commands."""

    signal: Any  # AbortSignal to cancel the command
    timeout: int
    cwd: str
    maxBuffer: int  # combined stdout/stderr byte cap


class ExecResult(TypedDict):
    stdout: str
    stderr: str
    code: int
    killed: bool
    truncated: bool


DEFAULT_EXEC_MAX_BUFFER = 256 * 1024 * 1024


async def _read_capped(
    stream: asyncio.StreamReader | None,
    limit: int,
    on_limit: Callable[[], None] | None = None,
) -> tuple[bytes, bool]:
    """读取一个管道，超过 ``limit`` 时停止并报告截断。"""
    if stream is None:
        return b"", False
    chunks: list[bytes] = []
    size = 0
    truncated = False
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            break
        remaining = limit - size
        if remaining <= 0:
            truncated = True
            if on_limit is not None:
                on_limit()
            break
        if len(chunk) > remaining:
            chunks.append(chunk[:remaining])
            size += remaining
            truncated = True
            if on_limit is not None:
                on_limit()
            break
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks), truncated


async def exec_command(
    command: str,
    args: list[str],
    cwd: str,
    options: ExecOptions | None = None,
) -> ExecResult:
    """Execute a shell command and return ``stdout``/``stderr``/``code``.

    Supports timeout and abort signal.
    """
    options = options or {}
    proc = await asyncio.create_subprocess_exec(
        command,
        *args,
        cwd=cwd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    killed = False
    loop = asyncio.get_running_loop()
    timeout_handle: asyncio.TimerHandle | None = None

    def kill_process() -> None:
        nonlocal killed
        if not killed:
            killed = True
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.terminate()
            # Force kill after 5 seconds if SIGTERM doesn't work.
            loop.call_later(5, _force_kill)

    def _force_kill() -> None:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()

    signal = options.get("signal")
    # Handle abort signal
    if signal is not None:
        if getattr(signal, "aborted", False):
            kill_process()
        else:
            signal.add_event_listener("abort", kill_process, once=True)

    # Handle timeout
    timeout = options.get("timeout")
    if timeout is not None and timeout > 0:
        timeout_handle = loop.call_later(timeout / 1000, kill_process)

    max_buffer = options.get("maxBuffer") or DEFAULT_EXEC_MAX_BUFFER
    stdout_bytes, stderr_bytes = b"", b""
    truncated = False
    try:
        (
            (stdout_bytes, stdout_truncated),
            (stderr_bytes, stderr_truncated),
        ) = await asyncio.gather(
            _read_capped(proc.stdout, max_buffer),
            _read_capped(proc.stderr, max_buffer),
        )
        truncated = stdout_truncated or stderr_truncated
        if truncated and proc.returncode is None:
            kill_process()
        code = await proc.wait()
        return ExecResult(
            stdout=stdout_bytes.decode("utf-8", "replace"),
            stderr=stderr_bytes.decode("utf-8", "replace"),
            code=(code if code is not None else 0) if not truncated else 1,
            killed=killed or truncated,
            truncated=truncated,
        )
    except Exception:  # noqa: BLE001 - mirrors the source's catch
        return ExecResult(stdout="", stderr="", code=1, killed=killed, truncated=False)
    finally:
        if timeout_handle is not None:
            timeout_handle.cancel()
        if signal is not None:
            signal.remove_event_listener("abort", kill_process)


RAW_STDOUT_RETRY_DELAY_MS = 10
_RETRYABLE_ERRNOS = (errno.ENOBUFS, errno.EAGAIN, errno.EWOULDBLOCK)


class _StdoutPage:
    """Lightweight stdout stand-in whose attribute access never recurses."""

    _redirected: bool = False

    def write(self, text: str) -> int:
        return _raw_stderr_write(text)

    def flush(self) -> None:
        return None

    def writelines(self, lines: Any) -> None:
        for line in lines:
            self.write(line)

    def isatty(self) -> bool:
        return False

    def __getattr__(self, name: str) -> Any:
        return getattr(_raw_stderr_stream(), name)


class StdoutTakeoverState:
    def __init__(
        self,
        raw_stdout_write: Any,
        raw_stderr_write: Any,
        original_stdout_write: TextIO,
    ) -> None:
        self.raw_stdout_write = raw_stdout_write
        self.raw_stderr_write = raw_stderr_write
        self.original_stdout_write = original_stdout_write


stdout_takeover_state: StdoutTakeoverState | None = None
_original_stdout: TextIO = sys.stdout
_pending_writes: list[asyncio.Task[None]] = []


def _raw_stderr_stream() -> TextIO:
    return (
        stdout_takeover_state.raw_stderr_write if stdout_takeover_state else sys.stderr
    )


def _raw_stderr_write(text: str) -> int:
    return _raw_stderr_stream().write(text)


def get_raw_stdout_write() -> Any:
    if stdout_takeover_state:
        return stdout_takeover_state.raw_stdout_write
    return sys.stdout.write


async def write_raw_stdout_chunk(text: str) -> None:
    while True:
        try:
            write = get_raw_stdout_write()
            write(text)
            stream = (
                stdout_takeover_state.original_stdout_write
                if stdout_takeover_state
                else sys.stdout
            )
            stream.flush()
            return
        except OSError as error:
            if error.errno not in _RETRYABLE_ERRNOS:
                raise
            await asyncio.sleep(RAW_STDOUT_RETRY_DELAY_MS / 1000)
        except ValueError:  # closed stream: not retryable
            raise


def take_over_stdout() -> None:
    global stdout_takeover_state
    if stdout_takeover_state:
        return

    raw_stdout_write = sys.stdout.write
    raw_stderr_write = sys.stderr
    original_stdout_write = sys.stdout

    page = _StdoutPage()
    sys.stdout = page  # type: ignore[assignment]

    stdout_takeover_state = StdoutTakeoverState(
        raw_stdout_write, raw_stderr_write, original_stdout_write
    )


def restore_stdout() -> None:
    global stdout_takeover_state
    if not stdout_takeover_state:
        return

    sys.stdout = stdout_takeover_state.original_stdout_write
    stdout_takeover_state = None


def is_stdout_taken_over() -> bool:
    return stdout_takeover_state is not None


def _write_failure(error: BaseException) -> None:
    print(f"Failed to write to stdout: {error}", file=sys.stderr)
    os._exit(1)


def write_raw_stdout(text: str) -> None:
    if len(text) == 0:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # No event loop: write synchronously (the port has no promise queue).
        try:
            get_raw_stdout_write()(text)
            (
                stdout_takeover_state.original_stdout_write
                if stdout_takeover_state
                else sys.stdout
            ).flush()
        except OSError as error:
            _write_failure(error)
        return
    task = loop.create_task(write_raw_stdout_chunk(text))
    _pending_writes.append(task)
    task.add_done_callback(_collect_write)


def _collect_write(task: asyncio.Task[None]) -> None:
    if task in _pending_writes:
        _pending_writes.remove(task)
    if not task.cancelled() and task.exception() is not None:
        _write_failure(task.exception() or RuntimeError("stdout write failed"))


async def wait_for_raw_stdout_backpressure() -> None:
    while True:
        # 只等待未完成的写任务：asyncio 3.14 的 gather 在全部 future 已完成时
        # 同步返回、不让出事件循环。已完成但尚未被 done 回调回收的任务会让
        # 循环永远拿不到调度机会，主线程 100% CPU 空转。
        pending = [task for task in _pending_writes if not task.done()]
        if not pending:
            return
        await asyncio.gather(*pending, return_exceptions=True)


async def flush_raw_stdout() -> None:
    await wait_for_raw_stdout_backpressure()
    await write_raw_stdout_chunk("")


class _SettingsSource(Protocol):
    """读取用户遥测设置的最小接口。"""

    def get_enable_install_telemetry(self) -> bool: ...


def is_install_telemetry_enabled(
    settings_manager: _SettingsSource,
    telemetry_env: str | None = None,
) -> bool:
    """环境变量优先，否则读取用户设置。"""
    if telemetry_env is None:
        telemetry_env = install_telemetry_override()
    return (
        is_truthy_env_flag(telemetry_env)
        if telemetry_env is not None
        else settings_manager.get_enable_install_telemetry()
    )

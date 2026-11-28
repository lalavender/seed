"""Shared command execution for extensions/tools."""

import asyncio
import contextlib
from typing import Any, TypedDict


class ExecOptions(TypedDict, total=False):
    """Options for executing shell commands."""

    signal: Any  # AbortSignal to cancel the command
    timeout: int
    cwd: str


class ExecResult(TypedDict):
    stdout: str
    stderr: str
    code: int
    killed: bool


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

    try:
        stdout_bytes, stderr_bytes = await proc.communicate()
        code = proc.returncode
        return ExecResult(
            stdout=stdout_bytes.decode("utf-8", "replace"),
            stderr=stderr_bytes.decode("utf-8", "replace"),
            code=code if code is not None else 0,
            killed=killed,
        )
    except Exception:  # noqa: BLE001 - mirrors the source's catch
        return ExecResult(stdout="", stderr="", code=1, killed=killed)
    finally:
        if timeout_handle is not None:
            timeout_handle.cancel()
        if signal is not None:
            signal.remove_event_listener("abort", kill_process)

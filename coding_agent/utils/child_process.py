"""子进程启动与同步执行辅助函数。"""

import subprocess
from typing import Any, TypedDict, cast


class SpawnOptions(TypedDict, total=False):
    """``spawn_process`` 接受的可选参数。"""

    stdio: str | list[str]
    cwd: str
    env: dict[str, str]
    shell: bool


class SpawnSyncOptions(SpawnOptions, total=False):
    """``spawn_process_sync`` 额外接受的输入与超时参数。"""

    input: str
    timeout: float
    encoding: str


class SpawnSyncResult(TypedDict, total=False):
    """同步执行结果；``error`` 仅在启动或等待失败时出现。"""

    status: int
    stdout: str
    stderr: str
    error: BaseException | None


def spawn_process(
    command: str, args: list[str], options: SpawnOptions | None = None
) -> subprocess.Popen[Any]:
    """启动子进程，默认给 stdout/stderr 建立管道。"""
    options = options or {}
    kwargs: dict[str, Any] = {}
    stdio = options.get("stdio")
    if stdio in (None, "pipe", ["pipe", "pipe", "pipe"]):
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.PIPE
    elif isinstance(stdio, str):
        kwargs["stdout"] = None
        kwargs["stderr"] = None
    cwd = options.get("cwd")
    if cwd is not None:
        kwargs["cwd"] = cwd
    env = options.get("env")
    if env is not None:
        kwargs["env"] = dict(env)
    if options.get("shell"):
        kwargs["shell"] = True
    return subprocess.Popen([command, *args], **kwargs)


def spawn_process_sync(
    command: str, args: list[str], options: SpawnSyncOptions | None = None
) -> SpawnSyncResult:
    """同步运行子进程到结束，并收集解码后的输出。"""
    options = options or {}
    stdin_data = options.get("input")
    timeout = options.get("timeout")
    timeout_seconds = timeout / 1000 if timeout is not None else None
    cwd = options.get("cwd")
    env = options.get("env")
    result: SpawnSyncResult = {"status": 0, "stdout": "", "stderr": "", "error": None}
    try:
        completed = subprocess.run(
            [command, *args],
            input=stdin_data,
            capture_output=True,
            cwd=cwd,
            env=dict(env) if env is not None else None,
            timeout=timeout_seconds,
            text=True,
            check=False,
        )
    except FileNotFoundError as error:
        result["status"] = 1
        result["error"] = error
        return result
    except subprocess.TimeoutExpired as error:
        result["status"] = 1
        result["error"] = error
        result["stdout"] = cast("str", error.stdout or "")
        result["stderr"] = cast("str", error.stderr or "")
        return result
    result["status"] = completed.returncode
    result["stdout"] = completed.stdout or ""
    result["stderr"] = completed.stderr or ""
    return result

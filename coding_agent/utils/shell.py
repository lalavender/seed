"""Shell 解析、子进程与环境辅助。"""

import os
import signal
import subprocess
import sys
from contextlib import suppress
from typing import Any, NotRequired, TypedDict, cast

from ..app_config import get_bin_dir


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


_TRACKED_DETACHED_CHILD_PIDS: set[int] = set()


class ShellConfig(TypedDict):
    """启动 shell 所需的可执行文件与参数。"""

    shell: str
    args: list[str]
    commandTransport: NotRequired[str]


def _is_legacy_wsl_bash_path(path: str) -> bool:
    normalized = path.replace("/", "\\").lower()
    if not normalized.endswith("bash.exe"):
        return False
    parts = normalized.split("\\")
    return (
        len(parts) >= 4
        and parts[1].endswith(":")
        and parts[2] in ("windows",)
        and parts[3]
        in (
            "system32",
            "sysnative",
        )
    )


def _get_bash_shell_config(shell: str) -> ShellConfig:
    if _is_legacy_wsl_bash_path(shell):
        return {"shell": shell, "args": ["-s"], "commandTransport": "stdin"}
    return {"shell": shell, "args": ["-c"]}


def _find_bash_on_path() -> str | None:
    if sys.platform == "win32":
        result = spawn_process_sync("where", ["bash.exe"])
        stdout = result.get("stdout")
        if result.get("status") == 0 and stdout:
            first_match = stdout.strip().split("\n")[0].strip()
            if first_match and os.path.exists(first_match):
                return first_match
        return None

    result = spawn_process_sync("which", ["bash"])
    stdout = result.get("stdout")
    if result.get("status") == 0 and stdout:
        first_match = stdout.strip().split("\n")[0].strip()
        if first_match:
            return first_match
    return None


def get_shell_config(custom_shell_path: str | None = None) -> ShellConfig:
    """解析用于启动工具命令的 bash（或 sh）。"""
    if custom_shell_path:
        if os.path.exists(custom_shell_path):
            return _get_bash_shell_config(custom_shell_path)
        raise RuntimeError(f"Custom shell path not found: {custom_shell_path}")

    if sys.platform == "win32":
        paths: list[str] = []
        program_files = os.environ.get("PROGRAMFILES")
        if program_files:
            paths.append(os.path.join(program_files, "Git", "bin", "bash.exe"))
        program_files_x86 = os.environ.get("PROGRAMFILES(X86)")
        if program_files_x86:
            paths.append(os.path.join(program_files_x86, "Git", "bin", "bash.exe"))
        for path in paths:
            if os.path.exists(path):
                return _get_bash_shell_config(path)
        bash_on_path = _find_bash_on_path()
        if bash_on_path:
            return _get_bash_shell_config(bash_on_path)
        searched = "\n".join(f"  {path}" for path in paths)
        raise RuntimeError(
            "No bash shell found. Options:\n"
            "  1. Install Git for Windows: https://git-scm.com/download/win\n"
            "  2. Add your bash to PATH (Cygwin, MSYS2, etc.)\n"
            "  3. Set shellPath in settings.json\n\n"
            f"Searched Git Bash in:\n{searched}"
        )

    if os.path.exists("/bin/bash"):
        return _get_bash_shell_config("/bin/bash")

    bash_on_path = _find_bash_on_path()
    if bash_on_path:
        return _get_bash_shell_config(bash_on_path)

    return {"shell": "sh", "args": ["-c"]}


def get_shell_env() -> dict[str, str]:
    """返回把托管 bin 目录加入 ``PATH`` 开头后的环境变量。"""
    bin_dir = get_bin_dir()
    env = dict(os.environ)
    path_key = next((key for key in env if key.lower() == "path"), "PATH")
    current_path = env.get(path_key, "")
    path_entries = [entry for entry in current_path.split(os.pathsep) if entry]
    updated_path = (
        current_path
        if bin_dir in path_entries
        else os.pathsep.join([bin_dir, current_path])
    )
    env[path_key] = updated_path
    return env


def sanitize_binary_output(value: str) -> str:
    """移除输出中的控制字符与 Unicode 格式字符。"""

    def keep(char: str) -> bool:
        code = ord(char)
        if code in (0x09, 0x0A, 0x0D):
            return True
        if code <= 0x1F:
            return False
        return not 65529 <= code <= 65531

    return "".join(char for char in value if keep(char))


def track_detached_child_pid(pid: int) -> None:
    """记录需要随进程退出一并清理的子进程。"""
    _TRACKED_DETACHED_CHILD_PIDS.add(pid)


def untrack_detached_child_pid(pid: int) -> None:
    """移除已自行结束的子进程记录。"""
    _TRACKED_DETACHED_CHILD_PIDS.discard(pid)


def kill_tracked_detached_children() -> None:
    """终止所有已记录的子进程并清空列表。"""
    for pid in list(_TRACKED_DETACHED_CHILD_PIDS):
        kill_process_tree(pid)
    _TRACKED_DETACHED_CHILD_PIDS.clear()


def kill_process_tree(pid: int) -> None:
    """终止进程及其子进程；Unix 下优先终止整个进程组。"""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except OSError:
        with suppress(OSError):
            os.kill(pid, signal.SIGKILL)

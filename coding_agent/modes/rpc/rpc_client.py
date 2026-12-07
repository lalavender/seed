"""用 JSONL 子进程驱动 RPC 模式。

客户端启动 ``python -m coding_agent --mode rpc`` 子进程，按 LF 分帧收发
``RpcCommand`` / ``RpcResponse``（framing 见 :mod:`.jsonl`），把子进程 stdout 上
的非响应记录当事件分发给订阅者。
"""

import asyncio
import contextlib
import json
import os
import sys
import traceback
from collections.abc import Callable
from typing import Any, TypedDict, cast

from agent.types import AgentMessage, ThinkingLevel
from ai.types import ImageContent, Model

from ...core.agent_session_core import ModelCycleResult, SessionStats
from ...core.runtime import BashResult
from .jsonl import read_jsonl_lines, serialize_json_line
from .rpc_types import (
    QueueMode,
    RpcCommand,
    RpcResponse,
    RpcSessionState,
    RpcSlashCommand,
)

#: 等待单条响应的时间上限，与源码的 30 秒一致。
RESPONSE_TIMEOUT = 30.0

#: 等待 agent 变空闲的默认时间上限，与源码一致。
IDLE_TIMEOUT = 60.0

type RpcEvent = dict[str, Any]
"""子进程 stdout 上的一条事件记录；形状由 agent/session 事件定义。"""

type RpcEventListener = Callable[[RpcEvent], None]


class RpcClientOptions(TypedDict, total=False):
    """子进程启动选项。"""

    #: 替换默认的启动命令前缀（默认 ``[sys.executable, "-m", "coding_agent"]``）。
    #: 测试用它注入假 RPC 服务端，对应源码的 ``cliPath``。
    command: list[str]
    cwd: str
    env: dict[str, str]
    provider: str
    model: str
    args: list[str]


class RpcClientError(Exception):
    """RPC 通信失败：未启动、进程退出、命令返回 error 或超时。"""


class RpcClient:
    """RPC 子进程客户端。

    ``start()`` 后调用命令方法；订阅事件用 :meth:`on_event`，等待一轮结束用
    :meth:`wait_for_idle` 或 :meth:`prompt_and_wait`。
    """

    def __init__(self, options: RpcClientOptions | None = None) -> None:
        self._options: RpcClientOptions = options or {}
        self._process: asyncio.subprocess.Process | None = None
        self._stdin: asyncio.StreamWriter | None = None
        self._stdout_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._pending: dict[str, asyncio.Future[RpcResponse]] = {}
        self._listeners: list[RpcEventListener] = []
        self._request_id = 0
        self._stderr = ""
        self._exit_error: RpcClientError | None = None

    @property
    def stderr(self) -> str:
        """子进程 stderr 的累计内容，用于诊断启动失败。"""
        return self._stderr

    async def start(self) -> None:
        """启动子进程并开始读取 stdout/stderr。"""
        if self._process is not None:
            raise RpcClientError("client already started")

        argv = list(
            self._options.get("command") or [sys.executable, "-m", "coding_agent"]
        )
        argv += ["--mode", "rpc"]
        if provider := self._options.get("provider"):
            argv += ["--provider", provider]
        if model := self._options.get("model"):
            argv += ["--model", model]
        argv += self._options.get("args") or []

        env = dict(os.environ)
        env.update(self._options.get("env") or {})

        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=self._options.get("cwd"),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdin, stdout, stderr = process.stdin, process.stdout, process.stderr
        if stdin is None or stdout is None or stderr is None:
            process.kill()
            raise RpcClientError("无法为 agent 子进程建立 stdin/stdout/stderr 管道")

        self._exit_error = None
        self._stderr = ""
        self._process = process
        self._stdin = stdin
        self._stdout_task = asyncio.create_task(self._read_stdout(process, stdout))
        self._stderr_task = asyncio.create_task(self._read_stderr(stderr))

    async def stop(self) -> None:
        """终止子进程，并让所有等待中的请求失败。"""
        process = self._process
        if process is None:
            return
        self._process = None
        stdin = self._stdin
        self._stdin = None
        self._fail_pending(RpcClientError("client stopped"))

        tasks = [task for task in (self._stdout_task, self._stderr_task) if task]
        for task in tasks:
            task.cancel()
        if stdin is not None and not stdin.is_closing():
            stdin.close()
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=1)
            except TimeoutError:
                process.kill()
                await process.wait()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._stdout_task = None
        self._stderr_task = None

    def on_event(self, listener: RpcEventListener) -> Callable[[], None]:
        """订阅事件，返回取消订阅函数。"""

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        self._listeners.append(listener)
        return unsubscribe

    async def prompt(
        self, message: str, images: list[ImageContent] | None = None
    ) -> None:
        """发送提示词；流式事件通过 :meth:`on_event` 获取。"""
        await self._send({"type": "prompt", "message": message, "images": images})

    async def steer(
        self, message: str, images: list[ImageContent] | None = None
    ) -> None:
        """在运行中插入一条 steering 消息。"""
        await self._send({"type": "steer", "message": message, "images": images})

    async def follow_up(
        self, message: str, images: list[ImageContent] | None = None
    ) -> None:
        """在当前轮次结束后追加一条消息。"""
        await self._send({"type": "follow_up", "message": message, "images": images})

    async def abort(self) -> None:
        """中止当前操作。"""
        await self._send({"type": "abort"})

    async def new_session(self, parent_session: str | None = None) -> dict[str, Any]:
        """新建会话；扩展取消时结果含 ``cancelled``。"""
        return self._get_data(
            await self._send({"type": "new_session", "parentSession": parent_session})
        )

    async def get_state(self) -> RpcSessionState:
        """读取会话状态快照。"""
        return self._get_data(await self._send({"type": "get_state"}))

    async def set_model(self, provider: str, model_id: str) -> Model:
        """按 provider 与模型 id 切换模型。"""
        return self._get_data(
            await self._send(
                {"type": "set_model", "provider": provider, "modelId": model_id}
            )
        )

    async def cycle_model(self) -> ModelCycleResult | None:
        """切到下一个模型；没有可切换的模型时返回 ``None``。"""
        return self._get_data(await self._send({"type": "cycle_model"}))

    async def get_available_models(self) -> list[Model]:
        """列出已配置凭据的可用模型。"""
        data: dict[str, list[Model]] = self._get_data(
            await self._send({"type": "get_available_models"})
        )
        return data["models"]

    async def set_thinking_level(self, level: ThinkingLevel) -> None:
        """设置思考等级。"""
        await self._send({"type": "set_thinking_level", "level": level})

    async def cycle_thinking_level(self) -> ThinkingLevel | None:
        """切到下个思考等级；模型不支持思考时返回 ``None``。"""
        data: dict[str, ThinkingLevel] | None = self._get_data(
            await self._send({"type": "cycle_thinking_level"})
        )
        return None if data is None else data["level"]

    async def set_steering_mode(self, mode: QueueMode) -> None:
        """设置 streaming 期间的 steering 排队方式。"""
        await self._send({"type": "set_steering_mode", "mode": mode})

    async def set_follow_up_mode(self, mode: QueueMode) -> None:
        """设置 follow-up 的排队方式。"""
        await self._send({"type": "set_follow_up_mode", "mode": mode})

    async def compact(self, custom_instructions: str | None = None) -> dict[str, Any]:
        """手动压缩上下文。"""
        return self._get_data(
            await self._send(
                {"type": "compact", "customInstructions": custom_instructions}
            )
        )

    async def set_auto_compaction(self, enabled: bool) -> None:
        """开关自动压缩。"""
        await self._send({"type": "set_auto_compaction", "enabled": enabled})

    async def set_auto_retry(self, enabled: bool) -> None:
        """开关自动重试。"""
        await self._send({"type": "set_auto_retry", "enabled": enabled})

    async def abort_retry(self) -> None:
        """取消进行中的重试。"""
        await self._send({"type": "abort_retry"})

    async def bash(self, command: str) -> BashResult:
        """执行一条 bash 命令并返回结果。"""
        return self._get_data(await self._send({"type": "bash", "command": command}))

    async def abort_bash(self) -> None:
        """中止运行中的 bash 命令。"""
        await self._send({"type": "abort_bash"})

    async def get_session_stats(self) -> SessionStats:
        """读取会话统计。"""
        return self._get_data(await self._send({"type": "get_session_stats"}))

    async def export_html(self, output_path: str | None = None) -> str:
        """导出会话为 HTML，返回写入路径。"""
        data: dict[str, str] = self._get_data(
            await self._send({"type": "export_html", "outputPath": output_path})
        )
        return data["path"]

    async def switch_session(self, session_path: str) -> dict[str, Any]:
        """切换会话文件；扩展取消时结果含 ``cancelled``。"""
        return self._get_data(
            await self._send({"type": "switch_session", "sessionPath": session_path})
        )

    async def fork(self, entry_id: str) -> dict[str, Any]:
        """从指定条目 fork，返回被选中的文本与取消标记。"""
        return self._get_data(await self._send({"type": "fork", "entryId": entry_id}))

    async def clone(self) -> dict[str, Any]:
        """把当前分支复制成新会话。"""
        return self._get_data(await self._send({"type": "clone"}))

    async def get_fork_messages(self) -> list[dict[str, str]]:
        """列出可作为 fork 起点的用户消息。"""
        data: dict[str, list[dict[str, str]]] = self._get_data(
            await self._send({"type": "get_fork_messages"})
        )
        return data["messages"]

    async def get_last_assistant_text(self) -> str | None:
        """读取最后一条 assistant 消息的文本。"""
        data: dict[str, str | None] = self._get_data(
            await self._send({"type": "get_last_assistant_text"})
        )
        return data["text"]

    async def set_session_name(self, name: str) -> None:
        """设置会话显示名。"""
        await self._send({"type": "set_session_name", "name": name})

    async def get_messages(self) -> list[AgentMessage]:
        """读取会话内的全部消息。"""
        data: dict[str, list[AgentMessage]] = self._get_data(
            await self._send({"type": "get_messages"})
        )
        return data["messages"]

    async def get_commands(self) -> list[RpcSlashCommand]:
        """列出可用的扩展命令、提示词模板与 skill。"""
        data: dict[str, list[RpcSlashCommand]] = self._get_data(
            await self._send({"type": "get_commands"})
        )
        return data["commands"]

    async def wait_for_idle(self, timeout: float = IDLE_TIMEOUT) -> None:
        """等待一轮结束（收到 ``agent_end``）。

        与源码的 Promise 版不同，这是普通协程：要保证订阅先于提示词生效，用
        ``asyncio.gather`` 与 :meth:`prompt` 一起启动，或直接用
        :meth:`prompt_and_wait`。
        """
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()

        def on_event(event: RpcEvent) -> None:
            if event.get("type") == "agent_end" and not future.done():
                future.set_result(None)

        unsubscribe = self.on_event(on_event)
        try:
            await asyncio.wait_for(future, timeout)
        except TimeoutError as error:
            raise RpcClientError(
                f"Timeout waiting for agent to become idle. Stderr: {self._stderr}"
            ) from error
        finally:
            unsubscribe()

    async def collect_events(self, timeout: float = IDLE_TIMEOUT) -> list[RpcEvent]:
        """收集事件直到 ``agent_end``。"""
        future: asyncio.Future[list[RpcEvent]] = (
            asyncio.get_running_loop().create_future()
        )
        events: list[RpcEvent] = []

        def on_event(event: RpcEvent) -> None:
            events.append(event)
            if event.get("type") == "agent_end" and not future.done():
                future.set_result(events)

        unsubscribe = self.on_event(on_event)
        try:
            return await asyncio.wait_for(future, timeout)
        except TimeoutError as error:
            raise RpcClientError(
                f"Timeout collecting events. Stderr: {self._stderr}"
            ) from error
        finally:
            unsubscribe()

    async def prompt_and_wait(
        self,
        message: str,
        images: list[ImageContent] | None = None,
        timeout: float = IDLE_TIMEOUT,
    ) -> list[RpcEvent]:
        """发送提示词并收集本轮的全部事件。"""
        collector = asyncio.ensure_future(self.collect_events(timeout))
        try:
            await self.prompt(message, images)
        except BaseException:
            collector.cancel()
            raise
        return await collector

    def _handle_line(self, line: str) -> None:
        """分发一条 stdout 记录：先配对等待中的响应，其余当事件广播。"""
        try:
            parsed = json.loads(line)
        except ValueError:
            # 子进程 stdout 上混入的非 JSON 输出不属于协议，忽略。
            return
        if not isinstance(parsed, dict):
            return
        record: dict[str, Any] = parsed
        request_id = record.get("id")
        if record.get("type") == "response" and isinstance(request_id, str):
            future = self._pending.pop(request_id, None)
            if future is not None and not future.done():
                future.set_result(cast(RpcResponse, record))
                return
        for listener in self._listeners:
            try:
                listener(record)
            except Exception:
                # 与源码 handleLine 的 try/catch 一致：事件回调是调用方代码，
                # 它抛异常不能带走读循环，否则后续请求会全部等到超时。
                traceback.print_exc()

    def _fail_pending(self, error: RpcClientError) -> None:
        """让全部等待中的请求以同一个错误失败。"""
        pending = list(self._pending.values())
        self._pending.clear()
        for future in pending:
            if not future.done():
                future.set_exception(error)

    async def _read_stdout(
        self, process: asyncio.subprocess.Process, stream: asyncio.StreamReader
    ) -> None:
        """持续读取 stdout；EOF 意味着不会再有任何响应。

        ``finally`` 里的两步顺序不能交换：先让等待中的请求失败，再去等进程退出。
        stdout 关闭后进程可能还在跑，反过来的话调用方要一直等到
        ``RESPONSE_TIMEOUT`` 才报超时，拿不到任何错误信息。
        """
        try:
            async for line in read_jsonl_lines(stream):
                self._handle_line(line)
        finally:
            self._exit_error = RpcClientError(
                f"Agent process stdout closed (exit code={process.returncode}). "
                f"Stderr: {self._stderr}"
            )
            self._fail_pending(self._exit_error)
            await process.wait()

    async def _read_stderr(self, stream: asyncio.StreamReader) -> None:
        """收集 stderr 并转发到当前进程，便于定位子进程报错。"""
        while chunk := await stream.read(65536):
            text = chunk.decode("utf-8", errors="replace")
            self._stderr += text
            sys.stderr.write(text)

    async def _send(self, command: RpcCommand) -> RpcResponse:
        """发送一条命令并等待它的响应。"""
        process = self._process
        stdin = self._stdin
        if process is None or stdin is None:
            raise RpcClientError("Client not started")
        if self._exit_error is not None:
            raise self._exit_error
        if process.returncode is not None:
            self._exit_error = RpcClientError(
                f"Agent process exited (code={process.returncode}). "
                f"Stderr: {self._stderr}"
            )
            raise self._exit_error

        self._request_id += 1
        request_id = f"req_{self._request_id}"
        future: asyncio.Future[RpcResponse] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            stdin.write(serialize_json_line({**command, "id": request_id}).encode())
            await stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as error:
            self._pending.pop(request_id, None)
            raise RpcClientError(
                f"Agent process stdin error: {error}. Stderr: {self._stderr}"
            ) from error

        try:
            return await asyncio.wait_for(future, timeout=RESPONSE_TIMEOUT)
        except TimeoutError as error:
            self._pending.pop(request_id, None)
            raise RpcClientError(
                f"Timeout waiting for response to {command.get('type')}. "
                f"Stderr: {self._stderr}"
            ) from error

    def _get_data(self, response: RpcResponse) -> Any:
        """取出成功响应里的 ``data``；失败响应转成 :class:`RpcClientError`。

        返回 ``Any`` 是有意的：``data`` 的形状由发出的命令决定（协议里就是
        ``Any``），每个调用方法自己声明具体返回类型，与源码 ``getData<T>``
        的调用侧指定一致。
        """
        if not response.get("success"):
            raise RpcClientError(response.get("error") or "Unknown RPC error")
        return response.get("data")

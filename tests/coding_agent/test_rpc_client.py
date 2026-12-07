"""``modes.rpc.rpc_client`` 的 framing、错误路径与一次 prompt 往返。

回归对象：issue #11（上游 ``rpc-client.ts`` 未移植）。
子进程用临时 stub 服务端替代真实 agent，协议形状与 ``rpc_mode.py`` 一致。
"""

import asyncio
import sys
from pathlib import Path

import pytest

from coding_agent.modes.rpc import rpc_client
from coding_agent.modes.rpc.jsonl import read_jsonl_lines
from coding_agent.modes.rpc.rpc_client import RpcClient, RpcClientError

#: 最小 RPC 服务端：起动先吐一条非 JSON 行，然后逐行读命令按协议回复。
#: ``prompt`` 额外产出事件；``get_session_stats`` 返回 error 响应。
STUB_SERVER = """
import json
import sys

out = sys.stdout
out.write("not json at all\\n")
out.flush()

for raw in sys.stdin:
    line = raw.removesuffix("\\n")
    if not line:
        continue
    command = json.loads(line)
    request_id = command.get("id")
    command_type = command.get("type")

    if command_type == "get_session_stats":
        out.write(
            json.dumps(
                {
                    "id": request_id,
                    "type": "response",
                    "command": command_type,
                    "success": False,
                    "error": "stats unavailable",
                }
            )
            + "\\n"
        )
        out.flush()
        continue

    if command_type == "prompt":
        out.write(json.dumps({"type": "agent_start"}) + "\\n")
        out.write(json.dumps({"type": "agent_end", "messages": []}) + "\\n")
        data = {}
    elif command_type == "get_state":
        data = {"sessionId": "stub-session", "isStreaming": False}
    else:
        data = {}

    out.write(
        json.dumps(
            {
                "id": request_id,
                "type": "response",
                "command": command_type,
                "success": True,
                "data": data,
            }
        )
        + "\\n"
    )
    out.flush()
"""

REPO_ROOT = Path(__file__).resolve().parents[2]


def _isolated_env(tmp_path: Path) -> dict[str, str]:
    """隔离子进程：临时 agent 目录，且强制 import 当前工作树而不是 editable 安装。"""
    return {
        "SEED_CODING_AGENT_DIR": str(tmp_path / "agent"),
        "SEED_CODING_AGENT_SESSION_DIR": str(tmp_path / "sessions"),
        "PYTHONPATH": str(REPO_ROOT),
    }


#: 启动后立即退出的服务端，用于验证等待中的请求被拒绝。
EXITING_SERVER = "import sys\nsys.exit(3)\n"

#: 启动先吐一个事件，再逐行回响应。配合抛异常的订阅者验证读循环不死。
EVENT_SERVER = """
import json
import sys

sys.stdout.write(json.dumps({"type": "agent_start"}) + "\\n")
sys.stdout.flush()

for raw in sys.stdin:
    command = json.loads(raw.removesuffix("\\n"))
    sys.stdout.write(
        json.dumps(
            {
                "id": command.get("id"),
                "type": "response",
                "command": command.get("type"),
                "success": True,
                "data": {"sessionId": "after-event"},
            }
        )
        + "\\n"
    )
    sys.stdout.flush()
"""

#: 先吐 1 个非法 UTF-8 字节，再正常回响应。
INVALID_UTF8_SERVER = """
import json
import sys

sys.stdout.buffer.write(b"\\xff\\xfe bad bytes\\n")
sys.stdout.buffer.flush()

for raw in sys.stdin:
    command = json.loads(raw.removesuffix("\\n"))
    sys.stdout.write(
        json.dumps(
            {
                "id": command.get("id"),
                "type": "response",
                "command": command.get("type"),
                "success": True,
                "data": {"sessionId": "after-bad-bytes"},
            }
        )
        + "\\n"
    )
    sys.stdout.flush()
"""

#: 只读命令不回复，并把诊断信息写进 stderr，用于验证超时错误里带上 stderr。
SILENT_SERVER = """
import sys

sys.stderr.write("silent server: nothing to say\\n")
sys.stderr.flush()
for _raw in sys.stdin:
    pass
"""

#: 立刻关掉 stdout 但进程继续活着：读循环 EOF 而进程未退出。
CLOSED_STDOUT_SERVER = """
import os
import time

os.close(1)
time.sleep(30)
"""


def _write_server(tmp_path: Path, source: str) -> list[str]:
    script = tmp_path / "stub_rpc_server.py"
    script.write_text(source, encoding="utf-8")
    return [sys.executable, str(script)]


def _client(tmp_path: Path, source: str = STUB_SERVER) -> RpcClient:
    return RpcClient({"command": _write_server(tmp_path, source)})


def test_read_jsonl_lines_only_splits_on_lf() -> None:
    async def collect() -> list[str]:
        stream = asyncio.StreamReader()
        stream.feed_data(
            ('{"text":"a\u2028b\u2029c"}\r\n{"second":1}\n{"trailing":true}').encode()
        )
        stream.feed_eof()
        return [line async for line in read_jsonl_lines(stream)]

    assert asyncio.run(collect()) == [
        '{"text":"a\u2028b\u2029c"}',
        '{"second":1}',
        '{"trailing":true}',
    ]


def test_read_jsonl_lines_decodes_multibyte_split_across_chunks() -> None:
    async def collect() -> list[str]:
        stream = asyncio.StreamReader()
        payload = '{"text":"中文"}\n'.encode()
        # 在中文字符的 UTF-8 字节中间切开，验证增量解码。
        stream.feed_data(payload[:11])
        stream.feed_data(payload[11:])
        stream.feed_eof()
        return [line async for line in read_jsonl_lines(stream)]

    assert asyncio.run(collect()) == ['{"text":"中文"}']


def test_non_json_stdout_line_is_ignored(tmp_path: Path) -> None:
    async def run() -> dict:
        client = _client(tmp_path)
        await client.start()
        try:
            return await client.get_state()
        finally:
            await client.stop()

    # stub 启动先写了一条非 JSON 行，客户端忽略它，后续响应照常配对。
    assert asyncio.run(run())["sessionId"] == "stub-session"


def test_error_response_raises_client_error(tmp_path: Path) -> None:
    async def run() -> None:
        client = _client(tmp_path)
        await client.start()
        try:
            await client.get_session_stats()
        finally:
            await client.stop()

    with pytest.raises(RpcClientError, match="stats unavailable"):
        asyncio.run(run())


def test_process_exit_rejects_pending_request(tmp_path: Path) -> None:
    """子进程退出后，等待中的请求立刻以错误结束，而不是等到超时。"""

    async def run() -> None:
        client = _client(tmp_path, EXITING_SERVER)
        await client.start()
        try:
            await client.get_state()
        finally:
            await client.stop()

    with pytest.raises(RpcClientError, match="stdout closed"):
        asyncio.run(run())


def test_prompt_roundtrip_collects_events(tmp_path: Path) -> None:
    async def run() -> list[dict]:
        client = _client(tmp_path)
        await client.start()
        try:
            return await client.prompt_and_wait("hi", timeout=30)
        finally:
            await client.stop()

    events = asyncio.run(run())
    assert [event["type"] for event in events] == ["agent_start", "agent_end"]


def test_real_cli_get_state(tmp_path: Path) -> None:
    """真实 CLI：``python -m coding_agent --mode rpc`` 能启动并回一条响应。"""

    async def run() -> dict:
        client = RpcClient({"cwd": str(REPO_ROOT), "env": _isolated_env(tmp_path)})
        await client.start()
        try:
            return await client.get_state()
        finally:
            await client.stop()

    state = asyncio.run(run())
    assert state["sessionId"]
    assert state["isStreaming"] is False


def test_real_cli_abort_clears_queued_messages(tmp_path: Path) -> None:
    """真实 CLI：abort 清空排队消息，已取消的 steering 不会进入下一轮。"""

    async def run() -> dict:
        client = RpcClient({"cwd": str(REPO_ROOT), "env": _isolated_env(tmp_path)})
        await client.start()
        try:
            await client.steer("stale steering")
            await client.abort()
            return await client.get_state()
        finally:
            await client.stop()

    assert asyncio.run(run())["pendingMessageCount"] == 0


def test_real_cli_image_only_steer_keeps_queue_empty(tmp_path: Path) -> None:
    """真实 CLI：纯图片排队消息不写入文本计数。"""

    async def run() -> dict:
        client = RpcClient({"cwd": str(REPO_ROOT), "env": _isolated_env(tmp_path)})
        await client.start()
        try:
            await client.steer(
                "",
                images=[
                    {
                        "type": "image",
                        "data": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==",
                        "mimeType": "image/png",
                    }
                ],
            )
            return await client.get_state()
        finally:
            await client.stop()

    assert asyncio.run(run())["pendingMessageCount"] == 0


def test_listener_exception_does_not_kill_read_loop(tmp_path: Path) -> None:
    async def run() -> dict:
        client = _client(tmp_path, EVENT_SERVER)

        def broken_listener(_event: dict) -> None:
            raise RuntimeError("listener boom")

        # 订阅者抛异常是调用方代码的问题，读循环必须继续跑。
        client.on_event(broken_listener)
        await client.start()
        try:
            return await client.get_state()
        finally:
            await client.stop()

    assert asyncio.run(run())["sessionId"] == "after-event"


def test_invalid_utf8_byte_does_not_kill_read_loop(tmp_path: Path) -> None:
    async def run() -> dict:
        client = _client(tmp_path, INVALID_UTF8_SERVER)
        await client.start()
        try:
            return await client.get_state()
        finally:
            await client.stop()

    assert asyncio.run(run())["sessionId"] == "after-bad-bytes"


def test_closed_stdout_fails_pending_request_without_waiting_timeout(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        client = _client(tmp_path, CLOSED_STDOUT_SERVER)
        await client.start()
        try:
            # 进程还活着但 stdout 已关：必须立刻失败，不能干等 30 秒 RESPONSE_TIMEOUT。
            with pytest.raises(RpcClientError, match="stdout closed"):
                await client.get_state()
        finally:
            await client.stop()

    # 外层 wait_for 就是断言本身：超过 5 秒未失败即视为超时未报错。
    asyncio.run(asyncio.wait_for(run(), timeout=5))


def test_unanswered_request_times_out_with_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没有响应的请求必须超时失败，且把子进程 stderr 带进错误信息。"""
    monkeypatch.setattr(rpc_client, "RESPONSE_TIMEOUT", 0.5)

    async def run() -> None:
        client = _client(tmp_path, SILENT_SERVER)
        await client.start()
        try:
            # 让 stderr 读取任务先拿到内容，断言才不依赖调度顺序。
            await asyncio.sleep(0.1)
            await client.get_state()
        finally:
            await client.stop()

    with pytest.raises(
        RpcClientError, match="Timeout waiting for response to get_state"
    ) as raised:
        asyncio.run(run())
    assert "silent server" in str(raised.value)

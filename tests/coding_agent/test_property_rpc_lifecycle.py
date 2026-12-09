"""RPC 读循环必须隔离 listener 异常，后续响应仍能配对。"""

import asyncio
import json

from hypothesis import given, settings
from hypothesis import strategies as st

from coding_agent.modes.rpc.rpc_client import RpcClient


@settings(max_examples=25, deadline=None)
@given(event_type=st.text(min_size=0, max_size=20))
def test_listener_exception_does_not_stop_response_dispatch(event_type: str) -> None:
    """任意事件上的 listener 异常都不能阻止之后的响应完成 pending。"""

    async def run() -> dict:
        client = RpcClient()
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        client._pending["req_1"] = future
        seen: list[dict] = []

        def broken_listener(event: dict) -> None:
            seen.append(event)
            raise RuntimeError("listener boom")

        client.on_event(broken_listener)
        client._handle_line(json.dumps({"type": event_type}))
        client._handle_line(
            json.dumps(
                {
                    "id": "req_1",
                    "type": "response",
                    "success": True,
                    "data": {"ok": True},
                }
            )
        )
        return await future

    assert asyncio.run(run())["data"] == {"ok": True}


def test_invalid_json_and_non_object_lines_are_ignored() -> None:
    """坏行不能把读循环打断。"""
    client = RpcClient()
    client._handle_line("not json")
    client._handle_line("[]")
    client._handle_line("\xff")

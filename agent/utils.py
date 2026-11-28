"""通用辅助函数：JSON 序列化、时间戳与同步/异步回调适配。

源码大量使用 ``Promise<void> | void`` 风格的回调：同一个钩子既可能返回
协程，也可能直接返回结果。:func:`maybe_await` 统一处理这两种情况；
:func:`spawn` 负责启动无需等待的后台任务，并保留强引用防止被垃圾回收。
"""

import asyncio
import inspect
import json
from datetime import UTC, datetime
from typing import Any

from ai.utils.clock import iso_now as iso_now
from ai.utils.clock import now_ms as now_ms

_pending_tasks: set[asyncio.Task] = set()


async def maybe_await(value: Any) -> Any:
    """当 ``value`` 是 awaitable 时对其 await，否则原样返回。"""
    if inspect.isawaitable(value):
        return await value
    return value


def spawn(coro: Any) -> asyncio.Task:
    """以 fire-and-forget 方式启动一个 awaitable，并保留对该 task 的强引用。"""
    task = asyncio.ensure_future(coro)
    _pending_tasks.add(task)

    def _done(completed: asyncio.Task) -> None:
        _pending_tasks.discard(completed)
        if completed.cancelled():
            return
        # 模拟未处理的 promise rejection：通过事件循环的 handler 暴露该失败，
        # 而不是把它丢掉、让调用方继续等待。
        completed.result()

    task.add_done_callback(_done)
    return task


def to_jsonable(value: Any) -> Any:
    """把 dict、集合与异常转换为可 JSON 序列化的值。"""
    if isinstance(value, dict):
        return {key: to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [to_jsonable(item) for item in value]
    if isinstance(value, BaseException):
        return str(value)
    return value


def safe_json_stringify(value: Any, indent: int | None = None) -> str:
    """对应 ``JSON.stringify``（默认紧凑输出）及其兜底行为。

    源码模块把 ``JSON.stringify`` 包在 ``?? "undefined"`` 与
    ``catch -> "[unserializable]"`` 之中，两种行为都在这里实现。
    """
    if value is None:
        return "undefined"
    try:
        if indent is None:
            return json.dumps(
                to_jsonable(value), ensure_ascii=False, separators=(",", ":")
            )
        return json.dumps(to_jsonable(value), ensure_ascii=False, indent=indent)
    except Exception:  # noqa: BLE001 - 对应 JSON.stringify 的兜底
        return "[unserializable]"


def dumps(value: Any) -> str:
    """用于持久化的会话行。"""
    return json.dumps(to_jsonable(value), ensure_ascii=False, separators=(",", ":"))


def parse_iso_ms(timestamp: str) -> int:
    if not timestamp:
        return 0
    normalized = timestamp.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return 0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp() * 1000)

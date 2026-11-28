"""异步任务辅助函数。"""

import asyncio
from collections.abc import Coroutine


def start_background(coro: Coroutine[object, object, object]) -> None:
    """在后台运行协程：有事件循环时创建 task，否则用 ``asyncio.run`` 执行。"""
    try:
        asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        asyncio.run(coro)

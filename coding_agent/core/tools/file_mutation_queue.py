"""串行化同一文件的并发修改。"""

import asyncio
import os
from collections.abc import Awaitable, Callable

_file_mutation_queues: dict[str, asyncio.Lock] = {}
_queue_waiters: dict[str, int] = {}


def is_missing_path_error(error: BaseException) -> bool:
    """判断错误是否表示路径不存在或不是目录。"""
    return isinstance(error, OSError) and error.errno in (2, 20)  # ENOENT, ENOTDIR


def get_mutation_queue_key(file_path: str) -> str:
    """解析真实路径；路径尚不存在时退回到绝对路径。"""
    resolved_path = os.path.abspath(file_path)
    try:
        return os.path.realpath(resolved_path, strict=True)
    except OSError as error:
        if is_missing_path_error(error):
            return resolved_path
        raise


async def with_file_mutation_queue[T](
    file_path: str, fn: Callable[[], Awaitable[T]]
) -> T:
    """串行执行 ``fn``，与同一文件的其它修改互斥。"""
    key = get_mutation_queue_key(file_path)
    lock = _file_mutation_queues.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _file_mutation_queues[key] = lock
    _queue_waiters[key] = _queue_waiters.get(key, 0) + 1
    try:
        async with lock:
            return await fn()
    finally:
        remaining = _queue_waiters.get(key, 1) - 1
        if remaining <= 0:
            _queue_waiters.pop(key, None)
            if _file_mutation_queues.get(key) is lock:
                _file_mutation_queues.pop(key, None)
        else:
            _queue_waiters[key] = remaining

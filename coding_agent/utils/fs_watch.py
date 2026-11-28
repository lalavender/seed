"""容错的文件监视。

源码使用 ``node:fs.watch``；Python 移植版用一个小线程轮询修改时间，并保留
相同的监听器、错误回调和重试常量契约。
"""

import os
import threading
from collections.abc import Callable
from contextlib import suppress
from typing import Protocol

FS_WATCH_RETRY_DELAY_MS = 5000

WatchListener = Callable[[str, str], object]


class Closable(Protocol):
    """只要求 ``close()`` 的监视器契约。"""

    def close(self) -> None: ...


class FSWatcher:
    """轮询式监视器，提供与 ``node:fs.FSWatcher`` 相同的 ``close()`` 接口。"""

    def __init__(
        self, path: str, listener: WatchListener, on_error: Callable[[], None]
    ) -> None:
        self.path = path
        self.listener = listener
        self.on_error = on_error
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="seed-fs-watch"
        )
        self._thread.start()

    def close(self) -> None:
        """停止轮询线程。"""
        self._stop.set()

    def _snapshot(self) -> dict[str, float] | None:
        try:
            stat = os.stat(self.path)
        except OSError:
            return None
        if os.path.isdir(self.path):
            entries: dict[str, float] = {}
            try:
                for name in os.listdir(self.path):
                    try:
                        entries[name] = os.stat(os.path.join(self.path, name)).st_mtime
                    except OSError:
                        entries[name] = 0.0
            except OSError:
                return None
            return entries
        return {"": stat.st_mtime}

    def _run(self) -> None:
        previous = self._snapshot()
        while not self._stop.wait(0.25):
            current = self._snapshot()
            if current is None:
                self.on_error()
                continue
            if previous is None:
                previous = current
                self.listener("rename", os.path.basename(self.path))
                continue
            if current == previous:
                continue
            changed = set(current) ^ set(previous)
            changed_names = {name for name in changed if name}
            if not changed_names:
                changed_names = {
                    name for name in current if current.get(name) != previous.get(name)
                }
            previous = current
            for name in changed_names or {os.path.basename(self.path)}:
                with suppress(Exception):  # 监听器异常不得中断轮询
                    self.listener("change", name)


def close_watcher(watcher: Closable | None) -> None:
    """关闭监视器；关闭失败可忽略。"""
    if watcher is None:
        return
    with suppress(Exception):
        watcher.close()


def watch_with_error_handler(
    path: str, listener: WatchListener, on_error: Callable[[], None]
) -> FSWatcher | None:
    """创建监视器；创建失败时调用 ``on_error`` 并返回 ``None``。"""
    try:
        return FSWatcher(path, listener, on_error)
    except Exception:  # noqa: BLE001 - 创建失败时调用 on_error
        on_error()
        return None

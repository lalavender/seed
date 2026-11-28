"""可复用的倒计时定时器。"""

import math
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ui.tui import TUI


class CountdownTimer:
    """供对话框组件复用的倒计时定时器。"""

    def __init__(
        self,
        timeout_ms: int,
        tui: TUI | None,
        on_tick: Callable[[int], None],
        on_expire: Callable[[], None],
    ) -> None:
        self.interval_id: threading.Timer | None = None
        self.tui = tui
        self.on_tick = on_tick
        self.on_expire = on_expire
        self.remainingSeconds = math.ceil(timeout_ms / 1000)
        self.on_tick(self.remainingSeconds)

        self._schedule()

    def _schedule(self) -> None:
        """安排下一次 tick。"""
        timer = threading.Timer(1.0, self._on_interval)
        timer.daemon = True
        self.interval_id = timer
        timer.start()

    def _on_interval(self) -> None:
        """处理一次 tick，并在归零时触发过期回调。"""
        self.remainingSeconds -= 1
        self.on_tick(self.remainingSeconds)
        if self.tui is not None:
            self.tui.request_render()

        if self.remainingSeconds <= 0:
            self.dispose()
            self.on_expire()
            return

        self._schedule()

    def dispose(self) -> None:
        """取消未执行的定时器。"""
        if self.interval_id is not None:
            self.interval_id.cancel()
            self.interval_id = None

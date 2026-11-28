"""Port of ``src/utils/deprecation.ts`` - 输出去重后的弃用警告。

同一条消息只打印一次，用 set 去重；输出走 stderr，便于调用方把它与正常
stdout 分开。上游用 ``chalk.yellow`` 着色；本仓的 ``chalk`` 在
``utils/ansi.py`` 里，按 ``NO_COLOR`` / TTY 判定是否着色。
"""

import sys

from .ansi import chalk

_emitted_warnings: set[str] = set()


def warn_deprecation(message: str) -> None:
    """输出一条弃用警告，同一消息只输出一次。"""
    if message in _emitted_warnings:
        return
    _emitted_warnings.add(message)
    print(chalk.yellow(f"Deprecation warning: {message}"), file=sys.stderr)


def clear_deprecation_warnings_for_tests() -> None:
    """清空去重状态；仅供测试使用。"""
    _emitted_warnings.clear()

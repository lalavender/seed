"""扩展 ``pi.exec`` 的输出上限。"""

import asyncio
import sys

from coding_agent.core.runtime import exec_command


def test_exec_truncates_output_past_max_buffer() -> None:
    async def run():
        return await exec_command(
            sys.executable,
            ["-c", "print('x' * 200000)"],
            ".",
            {"maxBuffer": 1000},
        )

    result = asyncio.run(run())

    assert result["truncated"] is True
    assert len(result["stdout"]) <= 1000
    assert result["code"] != 0
    assert result["killed"] is True


def test_exec_returns_full_output_under_cap() -> None:
    async def run():
        return await exec_command(
            sys.executable, ["-c", "print('ok')"], ".", {"maxBuffer": 1000}
        )

    result = asyncio.run(run())

    assert result["truncated"] is False
    assert result["stdout"].strip() == "ok"
    assert result["code"] == 0

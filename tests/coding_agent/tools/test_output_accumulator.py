"""输出累积器落盘文件的行为。"""

import asyncio
import os
import stat
from pathlib import Path

from coding_agent.core.tools.output_accumulator import OutputAccumulator


def test_temp_output_file_is_private() -> None:
    async def run() -> str:
        accumulator = OutputAccumulator(
            {"maxLines": 1, "maxBytes": 10, "tempFilePrefix": "seed-perm-test"}
        )
        accumulator.append(b"a\nb\nc\n")
        await accumulator.close_temp_file()
        assert accumulator.tempFilePath is not None
        return accumulator.tempFilePath

    path = asyncio.run(run())
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
        assert mode == 0o600, oct(mode)
    finally:
        Path(path).unlink(missing_ok=True)

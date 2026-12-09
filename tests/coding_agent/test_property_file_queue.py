"""同一文件的修改队列必须互斥，并在结束后清理。"""

import asyncio
import tempfile
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from coding_agent.core.tools import file_mutation_queue


@settings(max_examples=15, deadline=None)
@given(task_count=st.integers(min_value=1, max_value=8))
def test_same_path_mutations_are_serialized(task_count: int) -> None:
    """并发任务不能同时进入临界区。"""
    with tempfile.TemporaryDirectory() as root:
        target = Path(root) / "file.txt"
        target.write_text("", encoding="utf-8")
        active = 0
        max_active = 0

        async def worker() -> None:
            nonlocal active, max_active

            async def mutate() -> None:
                nonlocal active, max_active
                active += 1
                max_active = max(max_active, active)
                await asyncio.sleep(0)
                active -= 1

            await file_mutation_queue.with_file_mutation_queue(str(target), mutate)

        async def run() -> None:
            await asyncio.gather(*(worker() for _ in range(task_count)))

        asyncio.run(run())
        assert max_active == 1
        assert file_mutation_queue._queue_waiters == {}
        assert file_mutation_queue._file_mutation_queues == {}

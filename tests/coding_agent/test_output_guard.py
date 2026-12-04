"""stdout 背压等待的回归测试。"""

import asyncio

import pytest

from coding_agent.core import runtime as output_guard


@pytest.fixture(autouse=True)
def _clean_pending_writes():
    output_guard._pending_writes.clear()
    yield
    output_guard._pending_writes.clear()


def test_wait_skips_done_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    """已完成但尚未被 done 回调回收的写任务不能让等待陷入同步空转。

    asyncio 3.14 的 gather 在全部 future 已完成时同步返回；旧实现会在
    回收回调执行前反复 gather 同一批已完成任务，主线程 100% CPU。
    """

    async def scenario() -> None:
        loop = asyncio.get_running_loop()

        async def write() -> None:
            return

        done_task = loop.create_task(write())
        await asyncio.sleep(0)
        assert done_task.done()
        output_guard._pending_writes.append(done_task)

        real_gather = asyncio.gather

        def guarded_gather(*futures, **kwargs):
            assert all(not future.done() for future in futures), (
                "gather 不应收到已完成的写任务"
            )
            return real_gather(*futures, **kwargs)

        monkeypatch.setattr(asyncio, "gather", guarded_gather)
        await asyncio.wait_for(output_guard.wait_for_raw_stdout_backpressure(), 1)

    asyncio.run(scenario())


def test_wait_awaits_unfinished_tasks() -> None:
    """未完成的写任务必须被等待，任务完成后等待才返回。"""

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        release = asyncio.Event()

        async def write() -> None:
            await release.wait()

        output_guard._pending_writes.append(loop.create_task(write()))
        waiter = asyncio.ensure_future(output_guard.wait_for_raw_stdout_backpressure())
        await asyncio.sleep(0)
        assert not waiter.done()

        release.set()
        await asyncio.wait_for(waiter, 1)

    asyncio.run(scenario())

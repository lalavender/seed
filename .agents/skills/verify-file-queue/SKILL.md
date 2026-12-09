---
name: verify-file-queue
description: "Verify the file-mutation-queue TLA+ model: one critical section per real path, no leaked lock after waiters finish or cancel. Use when changing with_file_mutation_queue or get_mutation_queue_key."
---

# Verify the file mutation queue

同一真实路径的文件修改，在任一时刻最多只有一个临界区；等待者完成、取消或抛异常后不能泄漏锁。

破坏它会让两个工具同时写同一个文件，交错覆盖丢用户修改；锁泄漏会让后续修改永远等待。

## 什么时候用

改动落在这些代码时，先跑本检查：

- `coding_agent/core/tools/file_mutation_queue.py` 的 `with_file_mutation_queue`、`get_mutation_queue_key`、`is_missing_path_error`。
- `_file_mutation_queues` / `_queue_waiters` 的清理条件。
- 调用 `with_file_mutation_queue` 的写文件工具或并发测试。

只改工具参数、返回文本或 UI 时可以跳过。

## 检查什么

- 模型：`formal/file_queue/FileQueue.tla`
- 配置：`formal/file_queue/FileQueue.cfg`
- 边界：`Clients = {1, 2, 3}`，`MaxOps = 8`。TLC 穷举这个边界内的所有请求、获取、释放、取消顺序。
- 主不变式：`MutualExclusion`，同时检查 `CriticalCount`。任一时刻处于 critical 的客户端至多一个，且 `owner` 与 critical 集合一致。
- 支撑不变式：`TypeOK`、`OwnerIsCritical`、`WaitingIsNotOwner`、`DoneIsNotOwner`。它们检查 owner 与状态不会互相矛盾，等待者/完成者不会仍持有 owner。

模型与代码的对应：

| 模型 | 代码 |
| --- | --- |
| 一个模型实例 | 一个 `get_mutation_queue_key(file_path)` 结果；不同真实路径互不影响 |
| `Request(c)` | 调用 `with_file_mutation_queue`，在进入 `async with lock` 前增加 `_queue_waiters[key]` |
| `Acquire(c)` | 拿到该 key 的 `asyncio.Lock`，进入临界区执行 `fn()` |
| `Release(c)` | `fn()` 返回或抛异常后离开 `async with`；`finally` 递减 waiter，最后一个等待者清理 lock |
| `Cancel(c)` | 等待中的协程在拿到锁前被取消；`finally` 同样递减 waiter 并清理 |
| `get_mutation_queue_key` | `realpath(..., strict=True)`；路径尚不存在且错误是 `ENOENT`/`ENOTDIR` 时退回 `abspath` |

模型把一次 `fn()` 调用折叠成一个不可分割的临界区步骤；不建模 `fn()` 内部的文件读写，也不建模多个进程之间的锁。

## 运行

在仓库根目录执行：

```bash
./.agents/skills/verify-file-queue/scripts/check.sh
```

预期：TLC 打印 `Model checking completed. No error has been found.`，退出码 0。当前基线约为 324 states generated / 98 distinct，depth 9。用 vendored `tools/tla/tla2tools.jar`（TLC 2.16）和 Java 11+。

## 读结果

每次 check 或 self-test 的结果都用 pstack 的 `/statechart` skill 读。它会把失败反例画成最短状态路径；不要把 `/statechart` 的命令或输出路径写进本 skill。

如果 TLC 报 `MutualExclusion` 或 `CriticalCount` 违反：

1. 在反例里找出哪个 `Acquire` 在 owner 非空时进入 critical，翻成 `with_file_mutation_queue` 的获取路径。
2. 核对 lock 是否真的按 key 唯一、`async with` 是否覆盖整个 `fn()`、`finally` 是否在所有退出路径上递减 waiter。
3. 先当作代码 bug 处理。不要弱化不变式或放宽模型来变绿。
4. 如果并发语义是有意改变的，同步修改模型、配置和本 skill 的对应表，再移动同步提交。
5. 如果反例在真实代码上无法复现，先修模型并记录差异。

## 证明检查仍然有效

```bash
./.agents/skills/verify-file-queue/scripts/self-test.sh
```

它运行 `formal/file_queue/FileQueueBuggy.tla`。变异体删掉 `Acquire` 的 `owner = NULL` 检查，让两个客户端同时进入 critical。预期 TLC 以退出码 12 报 `Invariant MutualExclusion is violated`，脚本打印 `自检通过`。

如果 self-test 通过（退出码 0）或报的是别的不变式，检查已经失效：先修变异体或模型。

## 覆盖与同步

- 覆盖的代码：`coding_agent/core/tools/file_mutation_queue.py` 中的 `get_mutation_queue_key`、`is_missing_path_error`、`with_file_mutation_queue`，以及 `_file_mutation_queues` / `_queue_waiters` 的清理逻辑。
- 未覆盖：跨进程锁、key 解析与加锁之间的符号链接竞态、`asyncio.Lock` 公平性/饥饿、真实文件内容与 fsync、工具层参数校验。
- 最近一次确认模型描述代码的提交：`b3f9ccb`（2026-12-09）。
- 在信任本检查前，先看覆盖代码有没有移动：

```bash
git diff --stat b3f9ccb -- coding_agent/core/tools/file_mutation_queue.py
```

如果输出非空，逐项核对上表；确认模型仍描述新代码后，才能把 `b3f9ccb` 前移到新提交。

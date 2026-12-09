---
name: verify-rpc-lifecycle
description: "Verify the RPC lifecycle TLA+ model: every request gets exactly one response or failure, EOF/stop fail all pending, and listener exceptions do not kill the read loop. Use when changing RpcClient send/read/stop or listener dispatch."
---

# Verify the RPC lifecycle

每个已发送的 RPC 请求最终恰好得到一个响应或一次失败，不会同时两者都有，也不会两者都没有；stdout EOF 或 `stop` 会把所有 pending 变成失败；事件 listener 抛异常不能终止 stdout 读循环。

破坏它会让请求永久挂起或丢结果；listener 异常杀死读循环后，后续所有请求都等到超时。

## 什么时候用

改动落在这些代码时，先跑本检查：

- `coding_agent/modes/rpc/rpc_client.py` 的 `_send`、`_handle_line`、`_read_stdout`、`_fail_pending`、`stop`。
- `_pending` 的插入、弹出、失败路径。
- stdout 读循环的异常处理或 listener 分发。

只改 RPC 命令参数、返回数据类型或 UI 时可以跳过。

## 检查什么

- 模型：`formal/rpc/RpcLifecycle.tla`
- 配置：`formal/rpc/RpcLifecycle.cfg`
- 边界：`Requests = {1, 2, 3}`，`MaxOps = 8`。TLC 穷举这个边界内的启动、发送、响应、listener 异常、stdout 关闭、停止顺序。
- 主不变式：
  - `Partition`：`sent = pending ∪ responded ∪ failed`，且三者两两不相交。它保证每个请求恰好有一个结局。
  - I08 的读循环假设：生产模型用 `ListenerBoom` 表示“listener 抛异常，但 pending 与读循环不变”。代码里对应的保护是 `_handle_line` 对每个 listener 的 `try/except`。
- 支撑不变式：`TypeOK`、`PendingOnlyRunning`、`StoppedNoStdout`、`ListenerKeepsPending`。

模型与代码的对应：

| 模型 | 代码 |
| --- | --- |
| `Start` | 启动 `RpcClient`，开始读 stdout 的循环 |
| `Send(r)` | `_send`：生成 request id，写入 `_pending[request_id] = future`，再写 stdin |
| `Response(r)` | `_handle_line`：匹配 `type=response` 的 id，`_pending.pop` 后 `future.set_result` |
| `ListenerBoom` | `_handle_line` 里 listener 抛异常；`except Exception` 打印后继续，读循环与 pending 不变 |
| `StdoutClose` | `_read_stdout` 的 `finally`：`_fail_pending(_exit_error)`，再 `await process.wait()` |
| `Stop` | `RpcClient.stop`：`_fail_pending(RpcClientError("client stopped"))` |

模型把请求 id 当成不透明标识；不建模响应内容 schema、stderr、stdin 写错误、`RESPONSE_TIMEOUT` 的计时器、事件 listener 的返回值。

## 运行

在仓库根目录执行：

```bash
./.agents/skills/verify-rpc-lifecycle/scripts/check.sh
```

预期：TLC 打印 `Model checking completed. No error has been found.`，退出码 0。当前基线约为 1,453 states generated / 500 distinct，depth 9。用 vendored `tools/tla/tla2tools.jar`（TLC 2.16）和 Java 11+。

## 读结果

每次 check 或 self-test 的结果都用 pstack 的 `/statechart` skill 读。它会把失败反例画成最短状态路径；不要把 `/statechart` 的命令或输出路径写进本 skill。

如果 TLC 报 `Partition` 违反：

1. 在反例里看哪个请求从 `pending` 消失却没有进 `responded` 或 `failed`，翻成 `_send` / `_handle_line` / `_read_stdout` / `stop` 的路径。
2. 核对 `_pending.pop` 与 `future.set_result`/`set_exception` 是否成对，EOF 和 stop 是否覆盖所有 pending。
3. 先当作代码 bug 处理。不要弱化不变式或删掉失败路径来变绿。

如果 self-test 报 `ReadLoopAlive` 违反，说明“listener 异常不能杀死读循环”的保护被破坏或模型把保护删掉了；核对 `_handle_line` 的 listener `try/except`。

## 证明检查仍然有效

```bash
./.agents/skills/verify-rpc-lifecycle/scripts/self-test.sh
```

它运行两个变异体：

- `formal/rpc/RpcLifecycleBuggy.tla`：把 listener 异常建模成读循环停止。预期 TLC 报 `ReadLoopAlive`。
- `formal/rpc/RpcLifecycleDropPending.tla`：stdout 关闭时只清空 pending，不加入 failed。预期 TLC 报 `Partition`。

两个都必须以退出码 12 报出对应不变式，脚本最后打印两次 `自检通过`。如果任一变异体通过（退出码 0）或报错不变式不匹配，检查已经失效。

## 覆盖与同步

- 覆盖的代码：`coding_agent/modes/rpc/rpc_client.py` 中的 `_send`、`_handle_line`、`_fail_pending`、`_read_stdout`、`stop`，以及 `_pending` 的生命周期。
- 未覆盖：真实子进程/管道行为、stdout 的 UTF-8 解码细节、stderr 收集、请求超时、事件 listener 的 payload、多个并发客户端。
- 最近一次确认模型描述代码的提交：`b3f9ccb`（2026-12-09）。
- 在信任本检查前，先看覆盖代码有没有移动：

```bash
git diff --stat b3f9ccb -- coding_agent/modes/rpc/rpc_client.py
```

如果输出非空，逐项核对上表；确认模型仍描述新代码后，才能把 `b3f9ccb` 前移到新提交。

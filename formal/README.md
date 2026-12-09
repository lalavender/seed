# 形式化模型

工具：TLA+ / TLC 2.16（`tools/tla/tla2tools.jar`，来自
`https://tla.msr-inria.inria.fr/tlatoolbox/dist/tla2tools.jar`）。

```bash
java -cp tools/tla/tla2tools.jar tlc2.TLC \
  -config formal/session/SessionTree.cfg formal/session/SessionTree.tla
java -cp tools/tla/tla2tools.jar tlc2.TLC \
  -config formal/file_queue/FileQueue.cfg formal/file_queue/FileQueue.tla
java -cp tools/tla/tla2tools.jar tlc2.TLC \
  -config formal/rpc/RpcLifecycle.cfg formal/rpc/RpcLifecycle.tla
java -cp tools/tla/tla2tools.jar tlc2.TLC \
  -config formal/rpc/RpcLifecycleBuggy.cfg formal/rpc/RpcLifecycleBuggy.tla
java -cp tools/tla/tla2tools.jar tlc2.TLC \
  -config formal/session/SessionTreeBuggy.cfg formal/session/SessionTreeBuggy.tla
java -cp tools/tla/tla2tools.jar tlc2.TLC \
  -config formal/file_queue/FileQueueBuggy.cfg formal/file_queue/FileQueueBuggy.tla
java -cp tools/tla/tla2tools.jar tlc2.TLC \
  -config formal/rpc/RpcLifecycleDropPending.cfg formal/rpc/RpcLifecycleDropPending.tla
```

模型与代码的对应：

- `SessionTree.tla`：`SessionManager` 的追加、分支、压缩与
  `build_session_context`。`ContextIds` 对应“摘要 + firstKept 保留段 + 压缩后条目”。
- `FileQueue.tla`：`with_file_mutation_queue` 的单文件互斥；一个模型实例对应一个
  `get_mutation_queue_key` 结果。
- `RpcLifecycle.tla`：`RpcClient` 的 pending/response/EOF/stop；`ListenerBoom` 不改变
  pending，对应 `_handle_line` 的 try/except。
- `RpcLifecycleBuggy.tla`：模型自检变异体，不是生产实现。TLC 找到
  `ReadLoopAlive` 反例，反例回放到父提交 `5020002^` 的真实测试失败（见
  `docs/evidence/parent-fail/5020002^-rpc-listener-original.log`）。

原始输出在 `formal/results/`。无错输出只表示“模型范围内穷举未发现违反”，不是
“全部证明”。

## 可失败性与项目内检查

每个通过模型都有一个变异体，用来证明检查会失败：

- `SessionTreeBuggy.tla`：上下文忽略压缩边界；TLC 报 `CompactionBoundary`。
- `FileQueueBuggy.tla`：`Acquire` 去掉 owner 检查；TLC 报 `MutualExclusion`。
- `RpcLifecycleBuggy.tla`：listener 异常杀死读循环；TLC 报 `ReadLoopAlive`。
- `RpcLifecycleDropPending.tla`：stdout 关闭丢掉 pending；TLC 报 `Partition`。

对应的项目内 skill：

- `.agents/skills/verify-session-tree/`
- `.agents/skills/verify-file-queue/`
- `.agents/skills/verify-rpc-lifecycle/`

每个 skill 的 `scripts/check.sh` 跑通过模型，`scripts/self-test.sh` 跑变异体并断言
预期不变式。检查结果用 pstack 的 `/statechart` skill 读；它负责把反例画成最短路径。
这些检查验证的是模型与代码的对应关系，不会自动读取 Python 实现；覆盖代码变动后要按
skill 里的同步提交逐项核对。

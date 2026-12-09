---
name: verify-session-tree
description: "Verify the session-tree TLA+ model: history stays a tree, context follows the leaf path, and compaction keeps the right boundary. Use when changing SessionManager append/branch/compaction or build_session_context."
---

# Verify the session tree

会话上下文只取 leaf 的根→叶路径；有压缩点时，上下文必须等于“摘要 + `firstKeptEntryId` 起的保留段 + 压缩点之后的条目”，压缩点之前的非保留消息不能回来。

破坏它有两种用户可见后果：已被摘要的旧消息重新进入上下文，撑爆窗口；或 `firstKeptEntryId` 之后本应保留的最近对话被丢掉。

## 什么时候用

改动落在这些代码时，先跑本检查：

- `agent/harness/session/manager.py` 的 `build_session_context`、`SessionManager.append_message`、`append_compaction`、`branch`、`reset_leaf`、`get_branch`。
- `CompactionEntry.firstKeptEntryId` 的读写或压缩切点逻辑。
- `tests/agent/test_session_manager.py`、`tests/agent/test_compaction*` 中与上下文组成有关的断言。

只改 UI、格式化、会话列表元信息时可以跳过。

## 检查什么

- 模型：`formal/session/SessionTree.tla`
- 配置：`formal/session/SessionTree.cfg`
- 边界：`MaxEntries = 5`，`MaxOps = 6`。TLC 穷举这个边界内的所有可达状态与步骤顺序。
- 主不变式：`CompactionBoundary`。它检查最后一个压缩点前后，上下文恰好包含摘要、保留段和压缩点之后的条目，不包含更早的非保留条目。
- 支撑不变式：`TypeOK`、`LeafPresent`、`ParentsPresent`、`NoSelfParent`、`LeafPathAcyclic`、`ContextSubsetPath`、`ContextSummaryFirst`。它们在每次运行中一起检查。

模型与代码的对应：

| 模型 | 代码 |
| --- | --- |
| `AppendMessage` / `AppendAssistant` | `SessionManager.append_message` → `_append_new_entry`；模型不建模 `_persist` 的落盘时机 |
| `AppendCompaction(id, kept)` | `SessionManager.append_compaction` 与 `CompactionEntry.firstKeptEntryId` |
| `Branch(id)` / `ResetLeaf` | `SessionManager.branch` / `reset_leaf`；读取侧对应 `get_branch` |
| `parent` / `PathOf` | `SessionEntry.parentId`，以及 `build_session_context` 从 leaf 回溯并反转的路径 |
| `ContextIds` | `build_session_context` 的压缩分支：摘要、`firstKeptEntryId` 保留段、压缩点之后的条目 |

模型把每条消息当成同一种不透明条目；不建模消息内容、标签、`session_info`、文件写入顺序或崩溃恢复。

## 运行

在仓库根目录执行：

```bash
./.agents/skills/verify-session-tree/scripts/check.sh
```

预期：TLC 打印 `Model checking completed. No error has been found.`，退出码 0。当前基线的状态数约为 151,415 generated / 67,036 distinct，depth 7；状态数会随 TLC 版本和常量微调，判断标准是“没有错误”，不是某个固定数字。

用 vendored `tools/tla/tla2tools.jar`（TLC 2.16）和 Java 11+；不需要联网。

## 读结果

每次 check 或 self-test 的结果都用 pstack 的 `/statechart` skill 读。它会画出状态图；失败时给出最短反例路径，并用步骤文字说明模型怎么走到违规状态。不要把 `/statechart` 的命令或输出路径写进本 skill。

如果 TLC 报 `CompactionBoundary` 违反：

1. 在反例里按上表把模型步骤翻成代码调用。
2. 到 `build_session_context` 的压缩分支核对：摘要是否先放、`firstKeptEntryId` 是否被找到、压缩点之后的条目是否全部保留、压缩点之前是否只保留 `firstKeptEntryId` 及其后。
3. 先当作代码 bug 处理。不要为了变绿而弱化不变式或删掉 `firstKeptEntryId` 的检查。
4. 如果代码改动是有意的（例如压缩语义确实要变），同步修改模型、配置和本 skill 的对应表，再移动同步提交。
5. 如果反例在真实代码上无法复现，说明模型抽象与代码不一致；先修模型，并记录原因。

## 证明检查仍然有效

```bash
./.agents/skills/verify-session-tree/scripts/self-test.sh
```

它运行 `formal/session/SessionTreeBuggy.tla`。变异体让 `ContextIds` 忽略压缩边界，返回整条 leaf 路径。预期 TLC 以退出码 12 报 `Invariant CompactionBoundary is violated`，脚本最后打印 `自检通过`。

如果 self-test 通过（退出码 0）或报的是别的不变式，检查已经失效：先修变异体或模型，不要相信 `check.sh` 的绿。

## 覆盖与同步

- 覆盖的代码：`agent/harness/session/manager.py` 中的 `build_session_context`、`SessionManager.append_message`、`append_compaction`、`branch`、`reset_leaf`、`get_branch`，以及 `CompactionEntry.firstKeptEntryId` 的形状。
- 未覆盖：持久化与崩溃（I05）、压缩 token 预算与 `prepare_compaction`（I04）、标签/`session_info`、会话列表、真实文件 I/O、UI。
- 最近一次确认模型描述代码的提交：`b3f9ccb`（2026-12-09）。
- 在信任本检查前，先看覆盖代码有没有移动：

```bash
git diff --stat b3f9ccb -- agent/harness/session/manager.py
```

如果输出非空，逐项核对上表；确认模型仍描述新代码后，才能把 `b3f9ccb` 前移到新提交。

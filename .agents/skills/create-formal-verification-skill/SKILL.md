---
name: create-formal-verification-skill
description: "Create a project-local TLA+ verification skill for a concurrent or state-machine subsystem: pick the invariant, write the model and its mutant, scaffold .agents/skills/verify-<topic> with check.sh and self-test.sh. Use when adding formal verification for a subsystem, turning an invariant from docs/evidence/invariant-catalog.md into a TLC model, or when asked to create a verify-* skill."
---

# 为一个子系统建立形式化验证技能

一次产出三样东西，缺一不算完成：

1. `formal/<topic>/` 下的通过模型和变异体，结果留在 `formal/results/`。
2. `.agents/skills/verify-<topic>/`，含 `SKILL.md` 与 `scripts/` 下的 `check.sh`、`self-test.sh`。
3. 两处登记：`docs/evidence/invariant-catalog.md` 与 `formal/README.md`。

判断完成的标准：一个没读过本对话的人，只跑 `.agents/skills/verify-<topic>/scripts/check.sh` 就知道代码有没有破坏契约，只跑同目录的 `self-test.sh` 就知道这个检查还有没有牙齿。

## 范本

三套现成实现，结构一致，照抄骨架只换模型和名字：

- `.agents/skills/verify-file-queue/`：最简单。单个互斥不变式，一个变异体。
- `.agents/skills/verify-rpc-lifecycle/`：两个变异体，恰好一次 + 保护读循环。
- `.agents/skills/verify-session-tree/`：状态空间最大，支撑不变式最多。

## 1. 判断该不该建模

先读 `docs/evidence/invariant-catalog.md`，同时满足三条才新开模型：

- 爆炸半径为 `高`：错误会丢会话、污染上下文、丢用户修改、卡死 RPC 或破坏文件。
- 可形式化为 `是`：核心是并发交错或状态机迁移。
- 现有模型没覆盖。同一状态机已经建模时，改那个模型，不要建第二份。

以下一律不进 `formal/`，用回归或 property 测试：纯函数、单线程顺序逻辑、字节级文本保持、文件系统写入顺序与崩溃、OS 权限语义、UI 状态。

## 2. 把契约压成一句话

用一句中文写清“什么永远为真”，再写“坏了用户会看到什么”。这句话就是主不变式，也是 SKILL.md 开头第一段。写不出这句话，说明还不该建模。

主不变式选能一句话说清用户可见后果的那条，通常只有一条。一个模型承载两个独立故障模式时（例如 RPC 的“恰好一次”与“读循环不被 listener 杀死”），每个模式配一个变异体，`self-test.sh` 里两行 `run_variant`，各自报自己的主不变式。支撑不变式只用来抓自相矛盾的状态（`TypeOK`、owner 与集合一致、完成者不持有 owner），不是越多越好。

## 3. 定边界与模型粒度

- 边界常量取能触发交错的最小值：先 `Clients = {1, 2, 3}` / `Requests = {1, 2, 3}`、`MaxOps = 8` 这一档跑通，用变异体确认契约确实可被打破，再放大。
- 一个模型实例对应一个真实作用域：一个锁 key、一个 RPC 客户端、一棵会话树。不要一个变量代表多个真实对象。
- 每个 TLA+ 动作必须能指到一个代码函数或一个 `await` 边界；指不上说明粒度错了。
- 显式决定折叠什么：一次 `fn()` 调用折成一步、消息内容当不透明条目、请求 id 当不透明标识。折叠项和放弃项都要写进 SKILL.md。

TLC 必须 `-workers 1`，`-metadir` 与 `-Djava.io.tmpdir` 指向 `mktemp -d`，否则会在仓库里留 `states/`。

## 4. 先写通过模型

`formal/<topic>/<Name>.tla` + `<Name>.cfg`，cfg 照 `formal/file_queue/FileQueue.cfg` 写。显式列 `CONSTANTS` 与 `INVARIANTS`，不加 `SYMMETRY`（除非已确认对称约简不改变反例）。通过模型跑到：

```
Model checking completed. No error has been found.
```

把输出存 `formal/results/<topic>-tlc.txt`，并记下 states / distinct / depth 作为基线。基线数字只用于发现“模型被悄悄改小”，不是通过条件。

## 5. 再写变异体，证明检查有牙齿

`formal/<topic>/<Name>Buggy.tla` + `.cfg`：

- 只破坏一个保护点，改完仍是一个合理的错误实现（例如删掉 `owner = NULL` 检查），不是语法垃圾。
- 优先照搬真实历史 bug 或 `invariant-catalog.md` 里的现实故障模式；能在旧提交上回放的反例最值钱。
- 跑 TLC 必须退出码 12，且报的是第 2 步的**主**不变式。报支撑不变式不算数。
- 若变异体不变红，检查无效：换变异点或修模型，不要改不变式。
- 输出存 `formal/results/<topic>-buggy-tlc.txt`。
- 变异体不进生产实现：`grep -rn "Buggy" --include='*.py'` 必须为空。

## 6. 建技能目录

复制 `.agents/skills/verify-file-queue/scripts/check.sh` 与 `self-test.sh`，只改这些位置：

| 位置 | 改成 |
| --- | --- |
| `formal/file_queue/FileQueue.{tla,cfg}` | 你的 `formal/<topic>/<Name>{.tla,.cfg}` |
| 注释里的模型名 | `<topic>` 的名字 |
| `formal/file_queue/FileQueueBuggy.{tla,cfg}` | 你的变异体路径 |
| `Invariant MutualExclusion is violated` | `Invariant <主不变式> is violated` |

有第二个变异体时，照 `verify-rpc-lifecycle/scripts/self-test.sh` 的 `run_variant` 写法追加一行，不要复制整段。

## 7. 写 SKILL.md

开头一段契约，之后六个固定 H2 小节，每节回答一个问题。照着 `verify-file-queue/SKILL.md` 的字数写，不写背景故事、不复述 TLA+ 语法。

- H1 标题之后的第一段：一句话契约 + 破坏后果，即第 2 步的两句话。
- **什么时候用**：具体文件、具体函数，加一行“只改 X 时可以跳过”。
- **检查什么**：模型与配置路径、边界常量、主不变式、支撑不变式各自检查什么，以及模型与代码的对应表（一行一个动作），最后一句说明折叠了什么、不建模什么。
- **运行**：仓库根目录下的命令、预期输出、退出码、基线与工具版本（vendored `tools/tla/tla2tools.jar`，TLC 2.16，Java 11+）。
- **读结果**：用 pstack 的 `/statechart` 读失败反例，只写“用它读”，不写它的命令和输出路径。失败排查顺序固定为：先当代码 bug，再核对模型对应表；不许弱化不变式或放宽边界来变绿。
- **证明检查仍然有效**：`self-test.sh` 命令、变异体预期报哪条不变式、退出码 12；再加一句“self-test 通过说明检查已失效，先修变异体”。
- **覆盖与同步**：覆盖的代码位置、明确未覆盖项、最近一次确认模型描述代码的提交号，以及核对命令 `git diff --stat <commit> -- <files>`。

用中文写正文，代码路径、函数名、不变式名保持原文。

## 8. 登记并验收

- `docs/evidence/invariant-catalog.md`：新不变量进表格，状态列写 `TLA+ 已建模`；“形式化范围”加一行模型与变异体。
- `formal/README.md`：在 TLC 命令列表、模型与代码对应、项目内 skill 清单三处各加一行。

验收清单，全部跑过才算完成：

```bash
./.agents/skills/verify-<topic>/scripts/check.sh
./.agents/skills/verify-<topic>/scripts/self-test.sh
./scripts/check.sh
git status --short
```

前两条退出码 0，self-test 打印 `自检通过`；第三条不因本次改动新增失败；第四条只包含自己的文件。

## 措辞红线

- 不许说“验证通过”“已证明”。只能写“TLC 在模型边界内穷举，未发现不变式违反”。
- 不许把边界改小、不变式删空、`MaxOps` 降到 1 来换取绿。
- 反例必须回放到真实代码：写成 Python 测试或脚本并在当前提交上运行。当前代码不复现的反例，先修模型，不算 bug。
- 代码语义变了就同步改模型、对应表、同步提交号与两处登记，同一次提交。

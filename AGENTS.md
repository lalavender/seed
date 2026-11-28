# AGENTS


# 开发规则

## 对话风格

- 保持回答简短精炼
- 提交信息、issue、PR 评论或代码中不使用 emoji
- 不要废话或过于热情的语气词
- 只使用技术性语言，直接表达
- 使用简洁、清晰、简单的语言。在使用不可避免的术语之前先定义它。
- 以如下方式解释非平凡的设计和问题：问题、具体示例或简短追踪、然后给出解决方案。说明为什么该解决方案是必要的，并区分它与可选的复杂性。
- 优先使用具体行为和小的示例，而非抽象总结、密集术语或未解释的变更列表。
- 当用户提问时，先回答问题，再进行编辑或运行实现命令。
- 当回应用户的反馈或分析时，先明确表示你同意还是不同意，然后再说明你做了什么改动。

## 代码质量

- 在进行大范围修改之前、在编辑尚未完整检查的文件之前、以及在被要求调查或审计时，完整阅读文件。不要依赖搜索片段进行大范围修改。
- 在推荐修复方案之前，检查同级实现（其他适配器、提供者、命令）如何处理相同的问题，并遵循该模式。如果偏离该模式，说明原因。
- 除非绝对必要，不使用 `Any`（来自 `typing`）。优先 `object`、`Protocol` 或具体类型。
- 不对类型检查器已保证类型的值进行运行时检查（不使用 `isinstance`、`hasattr`、`callable`、`type()` 比较或形状守卫来检查类型化参数、类型化回调结果或类型化声明）。仅在确定的信任边界（线路输入、经过 schema 检查的参数和实参）进行验证。
- 内联只有单一调用点的单行辅助函数。
- 检查 `site-packages` 中的 `.pyi` stub 或源码以确认外部 API 类型；不要猜测。
- **不使用内联导入**（`importlib.import_module`、函数内 `import`）。仅使用顶层导入。例外：避免循环导入时可在函数内导入，但需注释原因，且不用于类型导入。
- 在包中通过 `importlib.resources.files()` 解析包资源。不要直接使用 `__file__` 拼接路径；`importlib.resources` 可处理源码检出、已安装包和 zip 导入。
- 永远不要因为过时依赖的类型错误而移除或降级代码；应升级依赖。
- 使用项目声明的最低 Python 版本支持的语法。不依赖仅在新版本存在的语法，除非项目已声明该版本。
- 在移除看似有意保留的功能或代码之前，始终先询问。
- 除非用户要求，否则不保留向后兼容性。
- 永远不要硬编码按键/配置检查。将默认值加入 `DEFAULT_EDITOR_KEYBINDINGS` 或 `DEFAULT_APP_KEYBINDINGS`（或项目的配置常量），使其保持可配置。
- 永远不要直接修改生成的代码（如 `*_pb2.py`、`*_generated.py`）。更新定义/模式（如 `.proto`、OpenAPI spec、ORM 模型）后重新生成（参见生成器 README）。包含生成文件的 diff 总是可以的，即使重新生成包含无关的上游元数据变更。若生成数据目录被 gitignore：永远不要暂存它，也不要在 git 历史中查找它。

## Python 代码风格

- 文件：每个文件一个概念，以概念命名；不要单辅助函数文件，不要杂项文件。
  首行：模块 docstring 说明该文件用途。
  顺序：导入、导出的类型/协议、然后是公共入口点在前，其辅助函数按使用顺序排列在后；常量紧挨其第一个使用者上方。
  顶层声明之间空一行。
  按概念拆分文件，绝不按大小拆分：一个概念可以占用一个长文件（约 1,000 行以内没问题）；文件中的第二个概念就是拆分的理由。
- 函数：每个公开函数/类有 docstring 说明其功能或保证。内联注释解释非显而易见的“为什么”（成本、竞态、已决定的规则），绝不解释下一行做什么。单一职责的短函数（约 40 行需要理由；对 tagged union 的一个 `match` 是可以的）。不要用布尔标志参数来切换行为：用两个函数或一个 tagged 值。永远不要重复写相同的行。上下文放在最后：必需参数，然后是 `context`/`ctx`（始终必需；仅在错误报告路径上可选），然后是可选参数。
- 注释：新增或修改的 `#` 注释与 docstring 必须使用中文。标识符、类型名、协议字段、错误码和外部 API 名称保留原文；引用外部错误信息时保留原文，并用中文解释。
- 类型和检查：每个状态和结果使用 tagged union（`Enum` + `dataclass`、`Literal` + `Union`，或 `match` 可辨识的联合）。`cast` 仅在类型检查器无法表达已决定的不变量时使用，每个附简短原因。每个剩余的运行时检查都要指明其服务的信任边界（线路输入、经过 schema 检查的参数和实参、类型无法表达的声明策略）。同主机值是纯数据，按约定不可变：永不复制、冻结或遍历以强制执行；仅在决策要求时冻结项目拥有的元数据（如 `frozen=True` 的 dataclass）。不要针对损坏的适配器、调用者或我们自己的模块编写防御性代码。
- 成本和内存：热路径上不做决策未要求的工作（遍历、复制、编译、每次调用分配）。执行计数工作的函数通过其上下文进行计数；调用点不为其他方计数。缓存使用 `weakref.WeakKeyDictionary` 或 `weakref.WeakValueDictionary` 按所有者键控，每个有 GC 测试；不要模块级强缓存。`functools.lru_cache` 仅用于纯函数并评估内存。
- 命名和 API：使用设计中的词汇（`params`、`binding`、`principal key`），不发明同义词；使用已决定的错误码和原因。只导出后续层或应用需要的内容。不要开发或测试模式，不要未经请求的选项。
- 测试：每个源文件一个测试文件，每个机制一个测试类（`class Test<Mechanism>`），逐案覆盖层规范的测试列表；通过内存遥测适配器进行成本守卫；每个缓存和绑定都有 GC 测试。每个切片还要在 `tests/examples/NN-topic.py` 中添加一个或多个可运行示例，每个一个主题，跨切片编号，作为用户的参考编写（头部说明展示内容和运行方式，注释步骤，打印结果）。
- 切片：项目以垂直切片构建（`docs/slices.md`）。实现者和审查者完整阅读切片规范、`slices.md` 中的功能映射以及 `docs/design.md` 的全部内容，并对照三者检查工作；切片规范引用设计章节用于定位，而非作为阅读限制。
- 延迟工作：留给后续切片的任何内容都放入 `docs/slices.md` 中该切片下的 “Carry-over” 部分，在同一变更中；切片的规范和构建包含其部分的每个条目。
- 报告之前：像陌生人一样从上到下重新阅读每个更改的文件；每个文件必须在不跳转的情况下可理解。然后运行 `scripts/check.sh`（见 Commands）和该层的测试。

## 命令

- 代码更改后（非文档）：`ruff check .`、`ruff format --check .`、`mypy .`（或 `pyright`；或项目定义的 `scripts/check.sh`；完整输出，不截尾）。提交前修复所有错误和警告。不运行测试。
- 子项目 `apps/<name>` 可能不在根检查和根测试范围内。更改后还要运行 `cd apps/<name> && ./scripts/check.sh`；其测试套件是 `cd apps/<name> && pytest`。
- 当需要构建产物（wheel/sdist 或 `dist/`）时运行 `uv build` 或 `python -m build`：导入已构建包的测试或基准测试需要它。永远不要用它来类型检查或 lint：那是 `scripts/check.sh`，首选检查。
- 除非用户要求，永远不要运行完整的 `pytest`。
- 永远不要直接运行完整的 pytest 套件：它包含在端点/认证环境变量存在时激活的 e2e 测试。对于所有非 e2e 测试，从仓库根运行 `./test.sh`。它仅运行 `packages/*`。否则从包根运行特定测试：`pytest test/specific_test.py`。
- 如果你创建或修改了测试文件，运行它并迭代测试或实现直到通过。
- 对于集成测试（`tests/integration/`），使用 `tests/integration/harness.py` + faux provider。不使用真实提供者 API、密钥或付费 token。
- 当为修复 GitHub issue 添加回归测试时，在测试旁边添加注释注明 GitHub issue 编号。
- 对于临时脚本，将其 `write` 到临时文件（例如 `/tmp`），运行，按需编辑，完成后删除。不要在 `bash` 命令中嵌入多行脚本。
- 除非用户要求，永远不要提交。

## 依赖和安装安全

- 将依赖和 lockfile 更改视为已审查的代码。直接依赖（包括内部工作区依赖）固定为精确版本（`==`）。
- 更新关键依赖（如 `httpx`、`urllib3`、`cryptography`）时，必须阅读目标版本的 changelog/发布说明，并在应用更新前评估是否有任何更改可能影响功能。
- 本地水合/更新使用 `uv sync`（或 `pip install --require-hashes -r requirements.txt`）；干净/CI 风格使用 `uv sync --frozen`（或 `pip install --require-hashes --no-deps -r requirements.txt`）。除非用户要求，不要运行任意构建/安装脚本（不使用 `--no-build-isolation`，除非已审查）。
- 如果依赖元数据更改，用 `uv lock`（或 `poetry lock --no-update`）刷新 lockfile。
- 如果安装锁（`install-lock/`）需要重新生成，运行 `python scripts/generate_install_lock.py`（用 `--check` 或 `scripts/check.sh` 验证）。带构建钩子的新依赖需要审查，并在该脚本中显式加入允许列表条目；永远不要静默添加。
- 预提交阻止 lockfile 提交除非 `ALLOW_LOCKFILE_CHANGE=1`。除非用户希望提交 lockfile 更改，不要绕过。

## Git

多个会话可能同时在同一 cwd 中运行，每个修改不同的文件。触及你自己更改之外的未暂存、已暂存或未跟踪文件的 Git 操作会破坏其他会话的工作。遵循以下规则：

状态取证：

- 回答工作区、提交、分支、进程等可变状态问题时，必须在当轮执行命令取证（如 `git status --porcelain`、`git log -1`），禁止引用上一轮工具输出或记忆。
- 提交前重新读取 `git status --porcelain` 生成路径清单；不得复用之前的清单或结论。

提交：

- 只提交你在本次会话中更改的文件。
- 暂存显式路径（`git add <path1> <path2>`）；永远不要 `git add -A` / `git add .`。
- 提交前，运行 `git status` 并验证你只暂存了你的文件。
- 生成的代码文件（如 `*_generated.py`、`*_pb2.py`）可以始终与你的文件一起包含。
- 消息格式：`{feat,fix,docs}[(ai,tui,agent,coding-agent)]: <commit message>`（可选多行）。消息应信息丰富且简洁。

永远不要运行（会破坏其他 agent 的工作或绕过检查）：

- `git reset --hard`、`git checkout .`、`git clean -fd`、`git stash`、`git add -A`、`git add .`、`git commit --no-verify`。

如果发生 rebase 冲突：

- 仅在你修改的文件中解决冲突。
- 如果冲突在你未修改的文件中，中止并询问用户。
- 永远不要强制推送。

## Issue 和 PR

参见 `CONTRIBUTING.md` 了解贡献者门槛（自动关闭工作流、`lgtm`/`lgtmi`、质量标准）。

审查 PR 时：

- 除非用户明确要求，不要运行 `gh pr checkout`、`git switch` 或以其他方式将工作树移动到 PR 分支。
- 使用 `gh pr view`、`gh pr diff`、`gh api` 以及本地 `git show`/`git diff` 对照已获取的 ref 来检查 PR 元数据、提交和补丁，而不切换分支。
- 如果你需要 PR 文件内容，将其获取/读取到临时文件或使用 `git show <ref>:<path>` 而不切换分支。

创建 issue 时：

- 为受影响的包添加 `pkg:*` 标签（`pkg:agent`、`pkg:ai`、`pkg:coding-agent`、`pkg:tui`）；使用所有适用的标签。

发布 issue/PR 评论时：

- 将评论写入临时文件并使用 `gh issue/pr comment --body-file` 发布（永远不要通过 `--body` 发布多行 markdown）。
- 保持评论简洁、技术性，使用用户的语气。
- 每条 AI 发布的评论都以原始提示指定的 AI 生成免责声明行结尾。

通过提交关闭 issue 时：

- 在消息中包含 `fixes #<number>` 或 `closes #<number>`，以便合并时自动关闭 issue。对于多个 issue，每个 issue 重复关键字（`closes #1, closes #2`）；共享关键字（`closes #1, #2`）只关闭第一个。

## 编写插件代码

在 `apps/<name>` 中编写或审查插件代码（服务端和 worker 切面、契约、存储）之前，完整阅读并遵循 `docs/plugin-practices.md`。

## 构建 Web UI

对于构建或更改 Web UI（`apps/<name>/ui`），加载并遵循 `docs/ui.md`。

## 测试交互模式

对于测试交互模式，加载并遵循 `docs/interactive-testing.md`。

## 变更日志

位置：每个包一个 `CHANGELOG.md`（`packages/*/CHANGELOG.md`）。

`## [Unreleased]` 下的章节：`### Breaking Changes`（需要迁移的 API 更改）、`### Added`、`### Changed`、`### Fixed`、`### Removed`。

规则：

- 所有新条目放在 `## [Unreleased]` 下。先阅读完整章节并追加到现有子章节；永远不要重复它们。
- 已发布版本章节（例如 `## [0.12.2]`）不可变；永远不要修改它们。
- 当工作目标为 `main` 以外的分支时，不要创建变更日志条目。

署名：

- 内部（来自 issue）：`Fixed foo bar ([#123](https://github.com/<org>/<repo>/issues/123))`
- 外部贡献：`Added feature X ([#456](https://github.com/<org>/<repo>/pull/456) by [@username](https://github.com/username))`

## 发布

对于发布准备、发布、验证或恢复，加载并遵循 `docs/release.md`。

## 用户覆盖

如果用户的指令与本文档中的任何规则冲突，在执行其指令之前请求明确确认。只有确认后才执行。

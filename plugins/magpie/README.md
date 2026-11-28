# seed 的 magpie agent 插件

把 seed 接到 magpie 的 Agents 页，管理方式与 magpie 自带的 Pi 行一致：

- 从 magpie 的模型目录选模型；
- 选中的模型写进 `~/.seed/agent/settings.json` 的 `defaultProvider` / `defaultModel`；
- magpie 的 provider 块写进 `~/.seed/agent/models.json` 的 `providers.magpie`；
- 断开时恢复这两个文件里被 magpie 改过的键，用户自己的其他 provider 保持不动；
- Library 的 Instructions 和 Skills 分别写到 `~/.seed/agent/AGENTS.md` 和 `~/.seed/agent/skills`；
- seed 的请求按 User-Agent 归到 `seed`，magpie 的 Usage 页能看到。

## 安装

在 magpie 运行时执行：

```bash
magpie plugin add ./plugins/magpie
```

也可以直接安装单文件：

```bash
magpie plugin add ./plugins/magpie/seed.agent.js
```

安装后在 Agents 页出现 seed 行。首次连接会写入 `providers.magpie`，并修改 `settings.json` 的默认 provider / model。seed 在启动时读取这两个文件，改完需要重启 seed。

## 模型目录

插件每次连接或 catalog 变化时重建 `providers.magpie.models`，映射：

- `context_window` → `contextWindow`
- `max_output_tokens` → `maxTokens`（不超过 `contextWindow`）
- `modalities.input` 含 `image` → `input: ["text", "image"]`
- `reasoning_levels` → `thinkingLevelMap`
- `pricing`（USD/token）→ `cost`（USD/百万 token）
- 未知的上限和价格不写，交给 seed 的默认值。

## 限制

- 如果 `~/.seed/agent/settings.json` 里有 `enabledModels`，seed 只会从该列表里选模型；magpie 选中的模型不在列表里时，seed 会启动在列表的第一个模型。需要手动把该模型加入 `enabledModels`，或清空该列表。
- 本插件只负责 Agent 行、模型、配置、Library 和 Usage 归因。magpie 的 Sessions 页读取各 agent 的本地会话文件，这部分解析器在 magpie 上游按 agent 内置，插件接口不提供本地会话读取。要让 seed 的本地会话像 Pi 一样出现在 Sessions 页并可 Resume，需要在 magpie 上游增加 seed 会话解析器；seed 的会话格式与 Pi v3 JSONL 相同，所需改动较小。

## 移除

在 magpie 的 Settings -> Plugins 页移除这个路径插件；路径插件在列表里显示为安装时的绝对路径。也可以：

```bash
magpie plugin rm /absolute/path/to/plugins/magpie
```

移除或断开前，先在 Agents 页断开 seed 行，让 magpie 恢复 `models.json` 和 `settings.json`。

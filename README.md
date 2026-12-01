## seed agent

## 运行

首次使用先准备当前平台的运行时：

```bash
uv run python scripts/stage_runtime.py
runtime/darwin-arm64/python/bin/python3 -m coding_agent
```

也可以继续用 `uv run seed`。`runtime/` 是本地构建产物，不提交。
版本、来源和打包方式见 `docs/desktop-runtime.md`。

## 发布桌面端

推送 `desktop-v*` 标签会在 GitHub Actions 构建 macOS、Windows、Linux 安装包并上传到
同名 Release。版本、签名和产物说明见 `docs/desktop-release.md`。

## 开发检查

```bash
uv run check          # basedpyright 类型检查（配置见 pyproject [tool.basedpyright]）
uv run pytest tests -q
```

`check` 使用 `.basedpyright/baseline.json`：存量诊断被冻结，只有**新增**错误会让命令失败。
修好一批错误后刷新基线：`uv run check --writebaseline`（basedpyright 在错误减少时也会自动更新它）。


## seed agent

## 运行

```bash
uv run seed
```

## 开发检查

```bash
uv run check          # basedpyright 类型检查（配置见 pyproject [tool.basedpyright]）
uv run pytest tests -q
```

`check` 使用 `.basedpyright/baseline.json`：存量诊断被冻结，只有**新增**错误会让命令失败。
修好一批错误后刷新基线：`uv run check --writebaseline`（basedpyright 在错误减少时也会自动更新它）。


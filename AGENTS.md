# AGENTS

- 回答用中文，先回答再改代码；不用 emoji。
- 改动前完整读文件；只改任务涉及的文件，不加未被要求的抽象。
- 代码注释与 docstring 用中文；标识符、错误码、外部 API 名保留原文。
- 改完运行 `./scripts/check.sh`；测试失败必须修因，不许改测试绕过。
- 执行 `kill`、`pkill`、`killall`、`osascript ... quit` 前，先运行
  `./scripts/check_process_contract.py --command '<完整命令>'`；返回非 0 禁止执行。
  契约见 `docs/process-safety-contract.md`。
- 只暂存自己的文件；禁止 `git add -A`、`git reset --hard`、`git stash`、`git clean -fd`、`--no-verify`。
- 除非用户要求不要提交。

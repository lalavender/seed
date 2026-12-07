#!/usr/bin/env bash
# 仓库唯一检查入口：本地和 CI 都跑这一条。参数透传给 pytest。
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -x .venv/bin/python ]; then
  echo "缺少 .venv：先运行 uv sync" >&2
  exit 1
fi

.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/ty check
.venv/bin/python -m pytest tests -q "$@"

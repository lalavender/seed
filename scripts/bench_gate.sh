#!/usr/bin/env bash
# 可复跑 gate：固定负载基准 + 100x 目标 + TLC 三个生产模型。
set -euo pipefail
cd "$(dirname "$0")/.."

.venv/bin/python scripts/bench_evidence.py run --repeat 5
.venv/bin/python scripts/bench_evidence.py markdown --repeat 3
.venv/bin/python scripts/bench_gate.py

# 复用项目内 skill 的检查脚本：它们固定 -workers 1，并使用临时 -metadir。
.agents/skills/verify-session-tree/scripts/check.sh \
  > formal/results/session-tlc.txt 2>&1
.agents/skills/verify-file-queue/scripts/check.sh \
  > formal/results/file-queue-tlc.txt 2>&1
.agents/skills/verify-rpc-lifecycle/scripts/check.sh \
  > formal/results/rpc-tlc.txt 2>&1
grep -q 'No error has been found' formal/results/session-tlc.txt
grep -q 'No error has been found' formal/results/file-queue-tlc.txt
grep -q 'No error has been found' formal/results/rpc-tlc.txt
echo "formal gate passed: three production models have no invariant violation"

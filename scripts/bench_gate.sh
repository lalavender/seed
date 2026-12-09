#!/usr/bin/env bash
# 可复跑 gate：固定负载基准 + 100x 目标 + TLC 三个生产模型。
set -euo pipefail
cd "$(dirname "$0")/.."

.venv/bin/python scripts/bench_evidence.py run --repeat 5
.venv/bin/python scripts/bench_evidence.py markdown --repeat 3
.venv/bin/python scripts/bench_gate.py

java -cp tools/tla/tla2tools.jar tlc2.TLC \
  -config formal/session/SessionTree.cfg formal/session/SessionTree.tla \
  > formal/results/session-tlc.txt 2>&1
java -cp tools/tla/tla2tools.jar tlc2.TLC \
  -config formal/file_queue/FileQueue.cfg formal/file_queue/FileQueue.tla \
  > formal/results/file-queue-tlc.txt 2>&1
java -cp tools/tla/tla2tools.jar tlc2.TLC \
  -config formal/rpc/RpcLifecycle.cfg formal/rpc/RpcLifecycle.tla \
  > formal/results/rpc-tlc.txt 2>&1
grep -q 'No error has been found' formal/results/session-tlc.txt
grep -q 'No error has been found' formal/results/file-queue-tlc.txt
grep -q 'No error has been found' formal/results/rpc-tlc.txt
echo "formal gate passed: three production models have no invariant violation"

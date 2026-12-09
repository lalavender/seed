#!/usr/bin/env bash
# 自检：两个变异体必须分别触发 Partition 与 ReadLoopAlive；否则检查已失效。
set -euo pipefail

ROOT=$(git rev-parse --show-toplevel 2>/dev/null || true)
if [ -z "$ROOT" ]; then
  ROOT=$(cd "$(dirname "$0")/../../../.." && pwd)
fi
JAR="$ROOT/tools/tla/tla2tools.jar"

if [ ! -f "$JAR" ]; then
  echo "缺少 $JAR；按 tools/tla/README.md 重新获取 TLC 2.16。" >&2
  exit 2
fi
if ! command -v java >/dev/null 2>&1; then
  echo "需要 Java 11 或更高版本（TLC 2.16）。" >&2
  exit 2
fi

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

run_variant() {
  local spec=$1
  local cfg=$2
  local expected=$3
  local meta
  meta=$(mktemp -d)
  set +e
  output=$(java -Djava.io.tmpdir="$TMP" -cp "$JAR" tlc2.TLC -workers 1 -metadir "$meta" \
    -config "$ROOT/$cfg" "$ROOT/$spec" 2>&1)
  status=$?
  set -e
  rm -rf "$meta"

  printf '%s\n' "$output" | tail -6
  if [ "${status}" -ne 12 ]; then
    echo "自检失败：$cfg 退出码 ${status}，预期 12（不变式违反）。" >&2
    return 1
  fi
  if ! printf '%s\n' "$output" | grep -q "Invariant $expected is violated"; then
    echo "自检失败：$cfg 没有报 ${expected}。" >&2
    return 1
  fi
  echo "自检通过：$cfg 按预期触发 ${expected}。"
}

run_variant formal/rpc/RpcLifecycleBuggy.tla formal/rpc/RpcLifecycleBuggy.cfg ReadLoopAlive
run_variant formal/rpc/RpcLifecycleDropPending.tla formal/rpc/RpcLifecycleDropPending.cfg Partition

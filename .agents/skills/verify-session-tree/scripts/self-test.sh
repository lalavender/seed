#!/usr/bin/env bash
# 自检：变异体忽略压缩边界时，TLC 必须报 CompactionBoundary；否则检查已失效。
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

META=$(mktemp -d)
TMP=$(mktemp -d)
trap 'rm -rf "$META" "$TMP"' EXIT

set +e
OUTPUT=$(java -Djava.io.tmpdir="$TMP" -cp "$JAR" tlc2.TLC -workers 1 -metadir "$META" \
  -config "$ROOT/formal/session/SessionTreeBuggy.cfg" \
  "$ROOT/formal/session/SessionTreeBuggy.tla" 2>&1)
STATUS=$?
set -e

printf '%s\n' "$OUTPUT" | tail -6

if [ "$STATUS" -ne 12 ]; then
  echo "自检失败：变异体退出码 $STATUS，预期 12（不变式违反）。" >&2
  exit 1
fi
if ! printf '%s\n' "$OUTPUT" | grep -q "Invariant CompactionBoundary is violated"; then
  echo "自检失败：变异体没有报 CompactionBoundary。" >&2
  exit 1
fi

echo "自检通过：变异体按预期触发 CompactionBoundary。"

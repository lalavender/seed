#!/usr/bin/env bash
# 文件修改队列模型的通过检查：TLC 穷举 formal/file_queue/FileQueue.cfg 的有界状态空间。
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

java -Djava.io.tmpdir="$TMP" -cp "$JAR" tlc2.TLC -workers 1 -metadir "$META" \
  -config "$ROOT/formal/file_queue/FileQueue.cfg" \
  "$ROOT/formal/file_queue/FileQueue.tla"

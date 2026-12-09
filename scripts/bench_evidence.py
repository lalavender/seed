#!/usr/bin/env python3
"""固定负载基准、profile 与动态覆盖。

负载来自真实会话 JSONL：``snapshot`` 按文件大小选取固定的一批文件并写入
SHA-256 清单；``run`` 只接受清单校验通过的副本，避免会话继续增长后基线漂移。
Markdown 场景使用固定 20KB 文本和固定 10 字符追加步长，专门暴露流式路径的
二次复杂度。

常用命令::

    .venv/bin/python scripts/bench_evidence.py snapshot
    .venv/bin/python scripts/bench_evidence.py run --repeat 7
    .venv/bin/python scripts/bench_evidence.py profile
    .venv/bin/python scripts/bench_evidence.py coverage
    .venv/bin/python scripts/bench_evidence.py markdown
    .venv/bin/python scripts/bench_evidence.py callgraph
"""

from __future__ import annotations

import argparse
import asyncio
import cProfile
import hashlib
import io
import json
import os
import pstats
import shutil
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKLOAD_DIR = REPO_ROOT / "bench" / "workload" / "sessions"
LOCK_PATH = REPO_ROOT / "bench" / "workload.lock.json"
RESULTS_DIR = REPO_ROOT / "bench" / "results"
BASELINE_PATH = REPO_ROOT / "bench" / "baseline.json"
SOURCE_DIR = Path(
    os.environ.get(
        "SEED_BENCH_SOURCE",
        str(Path.home() / ".seed/agent/sessions/--Users-lavender-Documents-my-pi--"),
    )
)
SNAPSHOT_COUNT = 12
MARKDOWN_BYTES = 20_000
MARKDOWN_STEP = 10


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def snapshot(source_dir: Path = SOURCE_DIR, count: int = SNAPSHOT_COUNT) -> None:
    """从真实会话目录复制固定的一批文件，并写入可校验的清单。"""
    if not source_dir.is_dir():
        raise SystemExit(f"会话目录不存在：{source_dir}")
    files = sorted(
        (path for path in source_dir.glob("*.jsonl") if path.is_file()),
        key=lambda path: (-path.stat().st_size, path.name),
    )
    if len(files) < count:
        raise SystemExit(f"{source_dir} 只有 {len(files)} 个会话，少于 {count}")
    selected = files[:count]
    WORKLOAD_DIR.mkdir(parents=True, exist_ok=True)
    for old in WORKLOAD_DIR.glob("*.jsonl"):
        old.unlink()
    (WORKLOAD_DIR / ".session-info-cache.json").unlink(missing_ok=True)
    entries: list[dict[str, Any]] = []
    for path in selected:
        target = WORKLOAD_DIR / path.name
        shutil.copy2(path, target)
        entries.append(
            {
                "name": path.name,
                "bytes": target.stat().st_size,
                "sha256": _sha256(target),
            }
        )
    lock = {
        "source": str(source_dir),
        "selection": f"按文件大小降序取前 {count} 个 .jsonl",
        "files": entries,
        "total_bytes": sum(entry["bytes"] for entry in entries),
    }
    LOCK_PATH.write_text(
        json.dumps(lock, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"snapshot: {len(entries)} files, {lock['total_bytes']} bytes -> {WORKLOAD_DIR}"
    )


def verify_workload() -> dict[str, Any]:
    """校验工作负载存在且与清单一致；不一致时拒绝测量。"""
    if not LOCK_PATH.exists():
        raise SystemExit("缺少 bench/workload.lock.json，先运行 snapshot")
    lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    for entry in lock["files"]:
        path = WORKLOAD_DIR / entry["name"]
        if not path.is_file():
            raise SystemExit(f"缺少负载文件 {path}，先运行 snapshot")
        size = path.stat().st_size
        if size != entry["bytes"] or _sha256(path) != entry["sha256"]:
            raise SystemExit(f"负载文件已漂移：{path}，先运行 snapshot")
    return lock


def workload_paths(lock: dict[str, Any]) -> list[Path]:
    return [WORKLOAD_DIR / entry["name"] for entry in lock["files"]]


def _largest_path(lock: dict[str, Any]) -> Path:
    entry = max(lock["files"], key=lambda item: item["bytes"])
    return WORKLOAD_DIR / entry["name"]


def _session_open_context(path: Path) -> int:
    from agent.harness.session.manager import SessionManager

    manager = SessionManager.open(str(path))
    context = manager.build_session_context()
    manager.get_tree()
    return len(context["messages"])


def _session_load_context_all(paths: list[Path]) -> int:
    from agent.harness.session.manager import (
        build_session_context,
        load_entries_from_file,
    )

    total = 0
    for path in paths:
        entries = load_entries_from_file(str(path))
        total += len(build_session_context(entries)["messages"])
    return total


def _session_list_cwd(paths: list[Path]) -> int:
    from agent.harness.session.manager import list_sessions_for_cwd

    cwd = str(REPO_ROOT)
    return len(asyncio.run(list_sessions_for_cwd(cwd, str(WORKLOAD_DIR))))


def _session_list_cwd_cold(paths: list[Path]) -> int:
    from agent.harness.session.manager import SESSION_INFO_CACHE_NAME

    cache_path = WORKLOAD_DIR / SESSION_INFO_CACHE_NAME
    if cache_path.exists():
        cache_path.unlink()
    return _session_list_cwd(paths)


def _session_list_cwd_warm(paths: list[Path]) -> int:
    _session_list_cwd(paths)
    return _session_list_cwd(paths)


def _session_list_all(paths: list[Path]) -> int:
    from agent.harness.session.manager import list_sessions_from_dir

    return len(asyncio.run(list_sessions_from_dir(str(WORKLOAD_DIR))))


def _session_compaction(paths: list[Path]) -> int:
    from agent.harness.compaction.compactor import prepare_compaction
    from agent.harness.session.manager import load_entries_from_file

    largest = max(paths, key=lambda path: path.stat().st_size)
    entries = load_entries_from_file(str(largest))[1:]
    result = prepare_compaction(
        entries,
        {"enabled": True, "reserveTokens": 16384, "keepRecentTokens": 20000},
    )
    if result["ok"] is False:
        raise RuntimeError(result["error"])
    return 0 if result["value"] is None else len(result["value"]["messagesToSummarize"])


def _session_ops(lock: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    paths = workload_paths(lock)
    largest = _largest_path(lock)
    return {
        "session.open_context_largest": lambda: _session_open_context(largest),
        "session.load_context_all": lambda: _session_load_context_all(paths),
        "session.list_for_cwd_cold": lambda: _session_list_cwd_cold(paths),
        "session.list_for_cwd_warm": lambda: _session_list_cwd_warm(paths),
        "session.list_for_cwd": lambda: _session_list_cwd(paths),
        "session.list_from_dir": lambda: _session_list_all(paths),
        "session.prepare_compaction": lambda: _session_compaction(paths),
    }


def _median_run(fn: Callable[[], Any], repeat: int) -> dict[str, Any]:
    [fn() for _ in range(1)]
    samples: list[float] = []
    result: Any = None
    for _ in range(repeat):
        started = time.perf_counter()
        result = fn()
        samples.append(time.perf_counter() - started)
    return {
        "median_s": statistics.median(samples),
        "min_s": min(samples),
        "max_s": max(samples),
        "samples_s": samples,
        "result": result,
    }


def run(repeat: int = 7) -> dict[str, Any]:
    """运行会话基准并写入 bench/results/session.json。"""
    lock = verify_workload()
    results: dict[str, Any] = {
        "workload": {
            "source": lock["source"],
            "files": len(lock["files"]),
            "total_bytes": lock["total_bytes"],
            "largest_bytes": max(entry["bytes"] for entry in lock["files"]),
        },
        "repeat": repeat,
        "operations": {},
    }
    for name, op in _session_ops(lock).items():
        results["operations"][name] = _median_run(op, repeat)
        print(f"{name}: {results['operations'][name]['median_s']:.6f}s")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "session.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return results


def _profile_one(name: str, op: Callable[[], Any]) -> dict[str, Any]:
    profiler = cProfile.Profile()
    profiler.enable()
    op()
    profiler.disable()
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stem = name.replace(".", "_")
    profiler.dump_stats(str(RESULTS_DIR / f"{stem}.prof"))
    stream = io.StringIO()
    pstats.Stats(profiler, stream=stream).sort_stats("cumulative").print_stats(30)
    text = stream.getvalue()
    (RESULTS_DIR / f"{stem}.profile.txt").write_text(text, encoding="utf-8")
    top = []
    for line in text.splitlines():
        if line.strip().startswith(("ncalls", "{")) or "session/" in line:
            top.append(line.strip())
    return {"stat": str(RESULTS_DIR / f"{stem}.prof"), "top": top[:10]}


def profile() -> dict[str, Any]:
    """对每个会话操作采集一次 cProfile，并保存文本摘要。"""
    lock = verify_workload()
    result = {"operations": {}}
    for name, op in _session_ops(lock).items():
        result["operations"][name] = _profile_one(name, op)
        print(f"profiled {name}")
    (RESULTS_DIR / "profile.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return result


def coverage() -> dict[str, Any]:
    """在固定负载上采集动态覆盖，输出 JSON 与目标模块行覆盖率。"""
    import coverage as coverage_module

    lock = verify_workload()
    data_file = RESULTS_DIR / ".coverage"
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    cov = coverage_module.Coverage(
        data_file=str(data_file), branch=True, source=[str(REPO_ROOT)]
    )
    cov.start()
    for op in _session_ops(lock).values():
        op()
    cov.stop()
    cov.json_report(outfile=str(RESULTS_DIR / "coverage.json"))
    data = cov.get_data()
    targets = [
        "agent/harness/session/manager.py",
        "agent/harness/compaction/compactor.py",
        "agent/harness/compaction/branch_summarization.py",
        "agent/harness/compaction/utils.py",
        "coding_agent/modes/rpc/rpc_client.py",
        "coding_agent/core/tools/file_mutation_queue.py",
    ]
    summary: dict[str, Any] = {}
    for relative in targets:
        absolute = str(REPO_ROOT / relative)
        lines = data.lines(absolute) or []
        summary[relative] = {"covered_lines": len(lines)}
    result = {
        "workload": {
            "files": len(lock["files"]),
            "total_bytes": lock["total_bytes"],
        },
        "targets": summary,
        "json": str(RESULTS_DIR / "coverage.json"),
    }
    (RESULTS_DIR / "coverage_summary.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return result


def _markdown_component(text: str, style: Any = None) -> Any:
    from ui.tui.components.markdown import Markdown, MarkdownTheme

    def identity(value: str) -> str:
        return value

    theme = MarkdownTheme(
        heading=identity,
        link=identity,
        link_url=identity,
        code=identity,
        code_block=identity,
        code_block_border=identity,
        quote=identity,
        quote_border=identity,
        hr=identity,
        list_bullet=identity,
        bold=identity,
        italic=identity,
        strikethrough=identity,
        underline=identity,
    )
    return Markdown(text, 0, 0, theme, style)


def _markdown_color_style() -> Any:
    from ui.tui.components.markdown import DefaultTextStyle

    return DefaultTextStyle(color=lambda text: f"\x1b[31m{text}\x1b[39m")


def _markdown_doc(unit: str, size: int = MARKDOWN_BYTES) -> str:
    return (unit * (size // len(unit) + 1))[:size]


def _measure_markdown(doc: str, repeat: int, style: Any = None) -> dict[str, Any]:
    samples: list[float] = []
    for _ in range(repeat):
        component = _markdown_component("", style)
        started = time.perf_counter()
        for end in range(MARKDOWN_STEP, len(doc) + 1, MARKDOWN_STEP):
            component.set_text(doc[:end])
            component.render(80)
        samples.append(time.perf_counter() - started)
    incremental = _markdown_component("", style)
    for end in range(MARKDOWN_STEP, len(doc) + 1, MARKDOWN_STEP):
        incremental.set_text(doc[:end])
        incremental.render(80)
    full = _markdown_component(doc, style).render(80)
    return {
        "doc_bytes": len(doc),
        "median_s": statistics.median(samples),
        "samples_s": samples,
        "final_matches_full_render": incremental.render(80) == full,
        "result_lines": len(full),
    }


def markdown(repeat: int = 3) -> dict[str, Any]:
    units = {
        "plain": "word ",
        "punctuated": "word. ",
        "cjk": "中文段落，包含标点。",
        "multi_block": "word word.\n\n",
    }
    scenarios = {
        name: _measure_markdown(_markdown_doc(unit), repeat)
        for name, unit in units.items()
    }
    color = _markdown_color_style()
    for name in ("plain", "punctuated", "cjk"):
        scenarios[f"{name}_styled"] = _measure_markdown(
            _markdown_doc(units[name]), repeat, color
        )
    doc = _markdown_doc(units["plain"])
    scaling: dict[str, Any] = {}
    for size in (5000, 10000, 20000):
        scaling[str(size)] = _measure_markdown(
            _markdown_doc(units["plain"], size), repeat
        )
    result = {
        "doc_bytes": len(doc),
        "step": MARKDOWN_STEP,
        "width": 80,
        "scaling": scaling,
        "scenarios": scenarios,
        "final_matches_full_render": scenarios["plain"]["final_matches_full_render"],
        "result_lines": scenarios["plain"]["result_lines"],
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "markdown.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return result


def callgraph() -> dict[str, Any]:
    """为会话、压缩、RPC 与文件修改队列生成简化的调用边。"""
    import ast

    targets = [
        "agent/harness/session/manager.py",
        "agent/harness/compaction/compactor.py",
        "agent/harness/compaction/branch_summarization.py",
        "agent/harness/compaction/utils.py",
        "coding_agent/modes/rpc/rpc_client.py",
        "coding_agent/core/tools/file_mutation_queue.py",
    ]
    edges: list[dict[str, str]] = []
    for relative in targets:
        tree = ast.parse((REPO_ROOT / relative).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            source = f"{relative}::{node.name}"
            for child in ast.walk(node):
                if isinstance(child, ast.Call):
                    target = ""
                    if isinstance(child.func, ast.Name):
                        target = child.func.id
                    elif isinstance(child.func, ast.Attribute):
                        target = child.func.attr
                    if target:
                        edges.append({"from": source, "to": target})
    result = {"targets": targets, "edges": edges}
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "callgraph.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=["snapshot", "run", "profile", "coverage", "markdown", "callgraph"],
    )
    parser.add_argument("--repeat", type=int, default=7)
    args = parser.parse_args(argv)
    if args.command == "snapshot":
        snapshot()
    elif args.command == "run":
        run(args.repeat)
    elif args.command == "profile":
        profile()
    elif args.command == "coverage":
        coverage()
    elif args.command == "markdown":
        result = markdown(max(2, args.repeat))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == "callgraph":
        callgraph()
    return 0


if __name__ == "__main__":
    sys.exit(main())

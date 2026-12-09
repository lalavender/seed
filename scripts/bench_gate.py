#!/usr/bin/env python3
"""按基线阈值检查基准结果；失败时以非零退出。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE = REPO_ROOT / "bench" / "baseline.json"
RESULTS = REPO_ROOT / "bench" / "results"


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    baseline = load(BASELINE)
    session = load(RESULTS / "session.json")
    markdown = load(RESULTS / "markdown.json")
    failures: list[str] = []

    if session["workload"]["files"] != baseline["workload"]["files"]:
        failures.append("workload file count changed")
    if session["workload"]["total_bytes"] != baseline["workload"]["total_bytes"]:
        failures.append("workload bytes changed")

    for name, expected in baseline["session_median_s"].items():
        actual = session["operations"][name]["median_s"]
        limit = expected * 2.0
        if actual > limit:
            failures.append(f"{name}: {actual:.6f}s > {limit:.6f}s (2x baseline)")

    target = baseline["markdown"]["target_100x_s"]
    actual = markdown["scenarios"]["plain"]["median_s"]
    if actual > target:
        failures.append(
            f"markdown 20KB plain: {actual:.6f}s > 100x target {target:.6f}s"
        )
    for name, expected in baseline["markdown_scenarios"].items():
        scenario = markdown["scenarios"][name]
        if scenario["median_s"] > expected["target_s"]:
            failures.append(
                f"markdown {name}: {scenario['median_s']:.6f}s > {expected['target_s']:.6f}s"
            )
        if not scenario["final_matches_full_render"]:
            failures.append(f"markdown {name} output differs from full render")

    catalog = session.get("operations", {})
    warm = catalog.get("session.list_for_cwd_warm", {}).get("median_s")
    if warm is None or warm > baseline["catalog"]["target_warm_s"]:
        failures.append(
            f"catalog warm list: {warm} > target {baseline['catalog']['target_warm_s']}s"
        )

    if failures:
        print("gate failed:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print(
        "gate passed: session within 2x baseline; "
        f"markdown plain {actual:.6f}s <= {target:.6f}s; "
        "all configured Markdown scenarios match full render"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""比较当前 Markdown 与纯文本增量原型，并校验逐前缀输出一致。"""

from __future__ import annotations

import json
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from markdown_fast import FastMarkdown  # noqa: E402

from scripts.bench_evidence import _markdown_component  # noqa: E402

SIZE = 20_000
STEP = 10
REPEAT = 3


def check_correctness() -> tuple[bool, str]:
    doc = ("word " * (SIZE // 5))[:SIZE]
    for width in (1, 2, 20, 80, 81):
        baseline = _markdown_component("")
        prototype = FastMarkdown("", 0, 0, baseline.theme)
        for end in range(STEP, SIZE + 1, STEP):
            prefix = doc[:end]
            baseline.set_text(prefix)
            prototype.set_text(prefix)
            if prototype.render(width) != baseline.render(width):
                return False, f"mismatch width={width} end={end}"
    return True, "all prefixes match"


def measure(factory) -> float:
    doc = ("word " * (SIZE // 5))[:SIZE]
    samples: list[float] = []
    for _ in range(REPEAT):
        component = factory()
        started = time.perf_counter()
        for end in range(STEP, SIZE + 1, STEP):
            component.set_text(doc[:end])
            component.render(80)
        samples.append(time.perf_counter() - started)
    return sorted(samples)[len(samples) // 2]


def main() -> int:
    ok, message = check_correctness()
    print(f"correctness: {ok} ({message})")
    baseline = measure(lambda: _markdown_component(""))
    prototype = measure(lambda: FastMarkdown("", 0, 0, _markdown_component("").theme))
    result = {
        "doc_bytes": SIZE,
        "step": STEP,
        "width": 80,
        "correct": ok,
        "correctness_message": message,
        "baseline_median_s": baseline,
        "prototype_median_s": prototype,
        "speedup": baseline / prototype if prototype else 0,
    }
    out = Path(__file__).resolve().parents[1] / "results" / "markdown_prototype.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        traceback.print_exc()
        raise SystemExit(1) from None

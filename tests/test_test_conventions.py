"""测试类的命名约定：包含 ``test_`` 方法的类必须以 ``Test`` 开头。

``unittest`` 会收集任意类名的用例，``pytest`` 默认只收集 ``Test*``，两种收集规则
混用时用例会在换运行器后静默消失。命名统一后两种运行器看到同一批用例。
"""

import ast
from pathlib import Path

TESTS_ROOT = Path(__file__).resolve().parent


def test_test_classes_are_prefixed() -> None:
    """含 ``test_`` 方法的类必须以 ``Test`` 开头，否则换个运行器就会漏跑。"""
    offenders: list[str] = []
    for path in sorted(TESTS_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef) or node.name.startswith("Test"):
                continue
            if any(
                isinstance(item, ast.FunctionDef) and item.name.startswith("test_")
                for item in node.body
            ):
                offenders.append(
                    f"{path.relative_to(TESTS_ROOT)}:{node.lineno} {node.name}"
                )
    assert not offenders, "测试类名必须以 Test 开头：\n" + "\n".join(offenders)

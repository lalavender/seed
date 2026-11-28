"""Import smoke test: every ``coding_agent`` module must import cleanly."""

import importlib
import pkgutil

import coding_agent


def test_every_module_imports() -> None:
    """A failure means a broken module graph: missing module, import cycle, or non-Python extension."""
    names = ["coding_agent"]
    names.extend(
        info.name
        for info in pkgutil.walk_packages(coding_agent.__path__, "coding_agent.")
    )

    failures: list[str] = []
    for name in names:
        try:
            importlib.import_module(name)
        except Exception as error:  # noqa: BLE001 - collect every failure for one report
            failures.append(f"{name}: {type(error).__name__}: {error}")

    assert not failures, "failed modules:\n" + "\n".join(failures)

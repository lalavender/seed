"""项目包 autoload: false 作为用户包的过滤增量。"""

from coding_agent.core.package_manager import DefaultPackageManager
from coding_agent.core.settings import SettingsManager


def test_project_package_without_autoload_filters_user_package(tmp_path) -> None:
    manager = DefaultPackageManager(
        {
            "cwd": str(tmp_path),
            "agentDir": str(tmp_path / "agent"),
            "settingsManager": SettingsManager.in_memory(),
        }
    )
    entries = [
        {
            "pkg": {
                "source": "npm:demo",
                "autoload": False,
                "extensions": ["extensions/*.py"],
            },
            "scope": "project",
        },
        {"pkg": "npm:demo", "scope": "user"},
    ]

    deduped = manager._dedupe_packages(entries)

    assert len(deduped) == 1
    assert deduped[0]["scope"] == "user"
    assert deduped[0]["pkg"]["source"] == "npm:demo"
    assert deduped[0]["pkg"]["extensions"] == ["extensions/*.py"]

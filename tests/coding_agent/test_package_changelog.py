"""扩展包更新日志的读取。"""

import json
from pathlib import Path

from coding_agent.core.package_changelog import read_package_changelog


def _package(tmp_path: Path, changelog: str) -> Path:
    (tmp_path / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    return tmp_path


def test_reads_entries_newer_than_last_version(tmp_path: Path) -> None:
    root = _package(
        tmp_path,
        "## [1.2.0]\nnew\n\n## [1.1.0]\nold\n",
    )

    entries = read_package_changelog(str(root), "1.1.0")

    assert [entry["version"] for entry in entries] == ["1.2.0"]
    assert "new" in entries[0]["content"]


def test_uses_package_json_changelog_path(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").write_text("## [9.9.9]\nwrong\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "CHANGES.md").write_text(
        "## [1.0.0]\nright\n", encoding="utf-8"
    )
    (tmp_path / "package.json").write_text(
        json.dumps({"pi": {"changelogPath": "docs/CHANGES.md"}}), encoding="utf-8"
    )

    entries = read_package_changelog(str(tmp_path))

    assert entries[0]["version"] == "1.0.0"
    assert "right" in entries[0]["content"]


def test_reads_package_version(tmp_path: Path) -> None:
    from coding_agent.core.package_changelog import package_version

    (tmp_path / "package.json").write_text(
        json.dumps({"name": "demo", "version": "1.2.3"}), encoding="utf-8"
    )

    assert package_version(str(tmp_path)) == "1.2.3"

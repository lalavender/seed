"""扩展包更新日志的读取。

只负责找到 CHANGELOG 并筛出比已见版本更新的条目；启动提示与更新摘要的
接线还没做。
"""

import json
import os
from typing import TypedDict

from ..utils.version import ChangelogEntry, parse_changelog


class PackageChangelogEntry(TypedDict):
    version: str
    content: str


def _changelog_path(package_root: str) -> str:
    package_json = os.path.join(package_root, "package.json")
    configured: str | None = None
    if os.path.exists(package_json):
        try:
            with open(package_json, encoding="utf-8") as file:
                manifest = json.load(file)
            pi = manifest.get("pi") if isinstance(manifest, dict) else None
            if isinstance(pi, dict) and isinstance(pi.get("changelogPath"), str):
                configured = pi["changelogPath"]
        except OSError, ValueError:
            configured = None
    if configured:
        return os.path.join(package_root, configured)
    return os.path.join(package_root, "CHANGELOG.md")


def package_version(package_root: str) -> str | None:
    """读取包的 package.json 版本。"""
    package_json = os.path.join(package_root, "package.json")
    try:
        with open(package_json, encoding="utf-8") as file:
            manifest = json.load(file)
        version = manifest.get("version") if isinstance(manifest, dict) else None
        return version if isinstance(version, str) else None
    except OSError, ValueError:
        return None


def _version_tuple(version: str) -> tuple[int, int, int] | None:
    parts = version.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        return None
    return int(parts[0]), int(parts[1]), int(parts[2])


def read_package_changelog(
    package_root: str, last_version: str | None = None
) -> list[PackageChangelogEntry]:
    """返回比 ``last_version`` 更新的条目，按文件顺序。"""
    entries: list[ChangelogEntry] = parse_changelog(_changelog_path(package_root))
    threshold = _version_tuple(last_version) if last_version else None
    result: list[PackageChangelogEntry] = []
    for entry in entries:
        version = (entry["major"], entry["minor"], entry["patch"])
        if threshold is not None and version <= threshold:
            continue
        result.append(
            PackageChangelogEntry(
                version=f"{version[0]}.{version[1]}.{version[2]}",
                content=entry.get("content") or "",
            )
        )
    return result

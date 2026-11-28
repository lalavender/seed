"""CHANGELOG 解析与链接重写。"""

import os
import posixpath
import re
from typing import TypedDict
from urllib.parse import quote

from ..config import get_changelog_path  # noqa: F401 - 为兼容保留的重新导出

GITHUB_REPO = "earendil-works/pi"
CHANGELOG_LINK_BASE_PATH = "packages/coding-agent"
_LEGACY_REPO_RE = re.compile(
    r"^https://github\.com/(?:badlogic|earendil-works)/pi-mono(?=\/|$)"
)
_URL_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)
_INLINE_MARKDOWN_LINK_RE = re.compile(r"(!?\[[^\]\n]+\]\()([^\s)]+)((?:\s+[^)]*)?\))")


class ChangelogEntry(TypedDict, total=False):
    """一条 CHANGELOG 条目；``content`` 为标题下的正文。"""

    major: int
    minor: int
    patch: int
    content: str


def _entry_version(entry: ChangelogEntry) -> str:
    return f"{entry['major']}.{entry['minor']}.{entry['patch']}"


def _normalize_tag(version: str | ChangelogEntry) -> str:
    version_string = version if isinstance(version, str) else _entry_version(version)
    return version_string if version_string.startswith("v") else f"v{version_string}"


def _split_local_target(target: str) -> dict[str, str]:
    hash_index = target.find("#")
    before_hash = target if hash_index == -1 else target[:hash_index]
    fragment = "" if hash_index == -1 else target[hash_index:]
    query_index = before_hash.find("?")
    if query_index == -1:
        return {"fragment": fragment, "path_part": before_hash, "query": ""}
    return {
        "fragment": fragment,
        "path_part": before_hash[:query_index],
        "query": before_hash[query_index:],
    }


def _resolve_repository_path(target_path: str) -> str | None:
    normalized_target = target_path.replace("\\", "/")
    if normalized_target.startswith("/"):
        joined = posixpath.normpath(re.sub(r"^/+", "", normalized_target))
    else:
        joined = posixpath.normpath(
            posixpath.join(CHANGELOG_LINK_BASE_PATH, normalized_target)
        )
    if joined in (".", "..") or joined.startswith("../"):
        return None
    return joined


def _is_directory_target(original_path: str, repository_path: str) -> bool:
    if original_path.endswith("/"):
        return True
    basename = posixpath.basename(repository_path)
    return "." not in basename


def _normalize_changelog_link_target(target: str, tag: str) -> str:
    canonical_target = _LEGACY_REPO_RE.sub(f"https://github.com/{GITHUB_REPO}", target)
    repo_url = f"https://github.com/{GITHUB_REPO}"

    for route in ("blob", "tree"):
        for branch in ("main", "master"):
            floating_ref_prefix = f"{repo_url}/{route}/{branch}/"
            if canonical_target.startswith(floating_ref_prefix):
                canonical_target = f"{repo_url}/{route}/{tag}/{canonical_target[len(floating_ref_prefix) :]}"

    if canonical_target.startswith(("#", "//")) or _URL_SCHEME_RE.match(
        canonical_target
    ):
        return canonical_target

    split = _split_local_target(canonical_target)
    path_part = split["path_part"]
    if not path_part:
        return canonical_target

    repository_path = _resolve_repository_path(path_part)
    if not repository_path:
        return canonical_target

    route = "tree" if _is_directory_target(path_part, repository_path) else "blob"
    return f"https://github.com/{GITHUB_REPO}/{route}/{tag}/{quote(repository_path, safe='/')}{split['query']}{split['fragment']}"


def normalize_changelog_links(markdown: str, version: str | ChangelogEntry) -> str:
    """把 CHANGELOG 中的相对链接改写到对应版本标签的 GitHub URL。"""
    tag = _normalize_tag(version)

    def replace(match: re.Match[str]) -> str:
        prefix, target, suffix = match.group(1), match.group(2), match.group(3)
        return f"{prefix}{_normalize_changelog_link_target(target, tag)}{suffix}"

    return _INLINE_MARKDOWN_LINK_RE.sub(replace, markdown)


def _build_entry(version: tuple[int, int, int], lines: list[str]) -> ChangelogEntry:
    return ChangelogEntry(
        major=version[0],
        minor=version[1],
        patch=version[2],
        content="\n".join(lines).strip(),
    )


def parse_changelog(changelog_path: str) -> list[ChangelogEntry]:
    """解析 CHANGELOG.md 中 ``## x.y.z`` 标题下的条目。"""
    if not os.path.exists(changelog_path):
        return []

    try:
        with open(changelog_path, encoding="utf-8") as file:
            content = file.read()
        lines = content.split("\n")
        entries: list[ChangelogEntry] = []
        current_lines: list[str] = []
        current_version: tuple[int, int, int] | None = None

        for line in lines:
            if line.startswith("## "):
                if current_version is not None and current_lines:
                    entries.append(_build_entry(current_version, current_lines))
                version_match = re.search(r"##\s+\[?(\d+)\.(\d+)\.(\d+)\]?", line)
                if version_match:
                    current_version = (
                        int(version_match.group(1)),
                        int(version_match.group(2)),
                        int(version_match.group(3)),
                    )
                    current_lines = [line]
                else:
                    current_version = None
                    current_lines = []
            elif current_version is not None:
                current_lines.append(line)

        if current_version is not None and current_lines:
            entries.append(_build_entry(current_version, current_lines))
        return entries
    except Exception as error:  # noqa: BLE001 - 解析失败仅告警，返回空列表
        print(f"Warning: Could not parse changelog: {error}")
        return []


def compare_versions(v1: ChangelogEntry, v2: ChangelogEntry) -> int:
    """返回负数、0 或正数，表示 ``v1`` 小于、等于或大于 ``v2``。"""
    if v1["major"] != v2["major"]:
        return v1["major"] - v2["major"]
    if v1["minor"] != v2["minor"]:
        return v1["minor"] - v2["minor"]
    return v1["patch"] - v2["patch"]


def get_new_entries(
    entries: list[ChangelogEntry], last_version: str
) -> list[ChangelogEntry]:
    """返回比 ``last_version`` 新的条目。"""
    parts = last_version.split(".")
    parsed: list[int] = []
    for part in parts:
        try:
            parsed.append(int(part))
        except ValueError:
            parsed.append(0)
    while len(parsed) < 3:
        parsed.append(0)
    last: ChangelogEntry = {
        "major": parsed[0],
        "minor": parsed[1],
        "patch": parsed[2],
        "content": "",
    }
    return [entry for entry in entries if compare_versions(entry, last) > 0]

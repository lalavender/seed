"""版本、User-Agent 与 changelog。"""

import os
import platform
import posixpath
import re
import sys
from typing import TypedDict
from urllib.parse import quote

import httpx

from ..env import version_check_disabled


def get_seed_user_agent(version: str) -> str:
    """生成包含版本、平台与 Python 运行时信息的 User-Agent。"""
    runtime = f"python/{platform.python_version()}"
    return f"seed/{version} ({sys.platform}; {runtime}; {platform.machine()})"


GITHUB_REPOSITORY = "lalavender/seed"
LATEST_RELEASE_URL = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/releases/latest"
RELEASES_URL = f"https://github.com/{GITHUB_REPOSITORY}/releases"
DEFAULT_VERSION_CHECK_TIMEOUT_MS = 10_000
TAG_PREFIXES = ("desktop-v", "seed-v", "v")

_SEMVER_RE = re.compile(
    r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$"
)

type _VersionTuple = tuple[int, int, int, str | None]


class LatestRelease(TypedDict, total=False):
    """GitHub 最新发布；``version`` 已去掉标签前缀。"""

    version: str
    tag: str
    url: str
    note: str


class VersionCheckOptions(TypedDict, total=False):
    """版本查询选项。"""

    timeoutMs: int


def _valid(version: str) -> _VersionTuple | None:
    match = _SEMVER_RE.match(version.strip())
    if match is None:
        return None
    return (
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
        match.group(4),
    )


def _compare(a: _VersionTuple, b: _VersionTuple) -> int:
    for left, right in zip(a[:3], b[:3], strict=True):
        if left != right:
            return 1 if left > right else -1
    # 忽略 build metadata；正式版本排在预发布版本之前。
    if a[3] == b[3]:
        return 0
    if a[3] is None:
        return 1
    if b[3] is None:
        return -1
    return 1 if a[3] > b[3] else -1


def compare_package_versions(left_version: str, right_version: str) -> int | None:
    """比较两个版本号；任一版本无法解析时返回 ``None``。"""
    left = _valid(left_version)
    right = _valid(right_version)
    if left is None or right is None:
        return None
    return _compare(left, right)


def is_newer_package_version(candidate_version: str, current_version: str) -> bool:
    """判断候选版本是否比当前版本新；无法解析时退化为字符串比较。"""
    comparison = compare_package_versions(candidate_version, current_version)
    if comparison is not None:
        return comparison > 0
    return candidate_version.strip() != current_version.strip()


def version_from_tag(tag: str) -> str:
    """去掉 GitHub 标签里的 ``desktop-v``、``seed-v`` 或 ``v`` 前缀。"""
    tag = tag.strip()
    for prefix in TAG_PREFIXES:
        if tag.startswith(prefix):
            return tag[len(prefix) :]
    return tag


def release_from_payload(data: object) -> LatestRelease | None:
    """把 GitHub release API 的响应投影为 ``LatestRelease``。"""
    if not isinstance(data, dict):  # 线路数据校验
        return None
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.strip():
        return None
    version = version_from_tag(tag)
    if _valid(version) is None:
        return None
    release: LatestRelease = {"version": version, "tag": tag.strip()}
    url = data.get("html_url")
    if isinstance(url, str) and url.strip():
        release["url"] = url.strip()
    note = data.get("body")
    if isinstance(note, str) and note.strip():
        release["note"] = note.strip()
    return release


async def get_latest_release(
    current_version: str, options: VersionCheckOptions | None = None
) -> LatestRelease | None:
    """查询 GitHub 最新发布；离线、请求失败或响应无效时返回 ``None``。"""
    if version_check_disabled():
        return None

    timeout_ms = (options or {}).get("timeoutMs") or DEFAULT_VERSION_CHECK_TIMEOUT_MS
    try:
        async with httpx.AsyncClient(
            timeout=timeout_ms / 1000, follow_redirects=True
        ) as client:
            response = await client.get(
                LATEST_RELEASE_URL,
                headers={
                    "User-Agent": get_seed_user_agent(current_version),
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
    except httpx.HTTPError:
        return None

    if response.status_code != 200:
        return None

    try:
        data = response.json()
    except ValueError:
        return None
    return release_from_payload(data)


async def check_for_new_release(current_version: str) -> LatestRelease | None:
    """返回可用的新版本；查询过程出错时返回 ``None``。"""
    try:
        latest_release = await get_latest_release(current_version)
        version = latest_release.get("version") if latest_release else None
        if version and is_newer_package_version(version, current_version):
            return latest_release
        return None
    except Exception:  # noqa: BLE001 - 版本查询失败返回 None
        return None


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

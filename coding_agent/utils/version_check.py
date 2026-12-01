"""查询 GitHub 最新发布并比较语义化版本号。"""

import re
from typing import TypedDict

import httpx

from ..env import version_check_disabled
from .seed_user_agent import get_seed_user_agent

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

"""Npm/git/local package resolution.

- ``ignore`` uses ``coding_agent.utils.git.IgnoreMatcher`` (gitignore subset).
- ``minimatch``/``glob`` are replaced by a small in-module matcher and
  :mod:`glob` (same ``*``/``**``/``?``/``[]``/``{a,b}`` semantics).
- ``semver`` range logic is a local subset (``*``, ``^``, ``~``, comparators,
  ``x`` wildcards, ``||``, hyphen ranges); ordering uses
  ``coding_agent.utils.version.compare_package_versions``.
- ``node:fs``/``node:child_process`` use :mod:`os`, :mod:`asyncio`,
  :mod:`subprocess`.
- Installation is unchanged: npm packages are installed by the configured npm
  command (``--prefix``), git packages by ``git clone`` + optional checkout,
  local packages are referenced in place (the source never copies them).
- ``proper-lockfile`` is not used by this module (it is used by
  settings/auth/trust storage in other modules), so no lock helper is defined.
"""

import json
import os
import re
from collections.abc import Awaitable, Callable
from functools import cmp_to_key
from typing import TYPE_CHECKING, Any, Literal, Protocol, Required, TypedDict

from ai.utils.model_support import get_process_env
from coding_agent.core.workspace import add_ignore_rules
from coding_agent.utils.git import GitSource, IgnoreMatcher
from coding_agent.utils.paths import (
    to_posix_path,
)
from coding_agent.utils.version import compare_package_versions

if TYPE_CHECKING:
    from coding_agent.core.settings import SettingsManager


NETWORK_TIMEOUT_MS = 10000
UPDATE_CHECK_CONCURRENCY = 4
GIT_UPDATE_CONCURRENCY = 4

SourceScope = Literal["user", "project", "temporary"]
InstalledSourceScope = Literal["user", "project"]
MissingSourceAction = Literal["install", "skip", "error"]
SkillDiscoveryMode = Literal["seed", "agents"]


class PathMetadata(TypedDict, total=False):
    source: str
    scope: SourceScope
    origin: str  # "package" | "top-level"
    baseDir: str


class ResolvedResource(TypedDict):
    path: str
    enabled: bool
    metadata: PathMetadata


class ResolvedPaths(TypedDict):
    extensions: list[ResolvedResource]
    skills: list[ResolvedResource]
    prompts: list[ResolvedResource]
    themes: list[ResolvedResource]


class ProgressEvent(TypedDict, total=False):
    type: str  # "start" | "progress" | "complete" | "error"
    action: str  # "install" | "remove" | "update" | "clone" | "pull"
    source: str
    message: str


ProgressCallback = Callable[[ProgressEvent], None]


class PackageUpdate(TypedDict, total=False):
    source: str
    displayName: str
    type: str  # "npm" | "git"
    scope: InstalledSourceScope


class ConfiguredPackage(TypedDict, total=False):
    source: str
    scope: str  # "user" | "project"
    filtered: bool
    installedPath: str | None


class PackageManager(Protocol):
    async def resolve(
        self, on_missing: Callable[[str], Awaitable[MissingSourceAction]] | None = None
    ) -> ResolvedPaths: ...

    async def install(
        self, source: str, options: dict[str, Any] | None = None
    ) -> None: ...

    async def install_and_persist(
        self, source: str, options: dict[str, Any] | None = None
    ) -> None: ...

    async def remove(
        self, source: str, options: dict[str, Any] | None = None
    ) -> None: ...

    async def remove_and_persist(
        self, source: str, options: dict[str, Any] | None = None
    ) -> bool: ...

    async def update(self, source: str | None = None) -> None: ...

    def list_configured_packages(self) -> list[ConfiguredPackage]: ...

    async def resolve_extension_sources(
        self, sources: list[str], options: dict[str, Any] | None = None
    ) -> ResolvedPaths: ...

    def add_source_to_settings(
        self, source: str, options: dict[str, Any] | None = None
    ) -> bool: ...

    def remove_source_from_settings(
        self, source: str, options: dict[str, Any] | None = None
    ) -> bool: ...

    def set_progress_callback(self, callback: ProgressCallback | None) -> None: ...

    def get_installed_path(self, source: str, scope: SourceScope) -> str | None: ...


class PackageManagerOptions(TypedDict, total=False):
    cwd: str
    agentDir: str
    settingsManager: Required[SettingsManager]


class NpmSource(TypedDict, total=False):
    type: Required[Literal["npm"]]
    spec: Required[str]
    name: Required[str]
    version: str | None
    range: str | None
    pinned: bool


class LocalSource(TypedDict, total=False):
    type: Required[Literal["local"]]
    path: Required[str]


ParsedSource = NpmSource | GitSource | LocalSource


class ConfiguredUpdateSource(TypedDict, total=False):
    source: Required[str]
    scope: Required[InstalledSourceScope]


class NpmUpdateTarget(ConfiguredUpdateSource, total=False):
    parsed: Required[NpmSource]


class GitUpdateTarget(ConfiguredUpdateSource, total=False):
    parsed: Required[GitSource]


class SeedManifest(TypedDict, total=False):
    extensions: list[str]
    skills: list[str]
    prompts: list[str]
    themes: list[str]


class PackageFilter(TypedDict, total=False):
    extensions: list[str]
    skills: list[str]
    prompts: list[str]
    themes: list[str]


ResourceType = Literal["extensions", "skills", "prompts", "themes"]

RESOURCE_TYPES: list[ResourceType] = ["extensions", "skills", "prompts", "themes"]

FILE_PATTERNS: dict[ResourceType, re.Pattern[str]] = {
    "extensions": re.compile(r"\.py$"),
    "skills": re.compile(r"\.md$"),
    "prompts": re.compile(r"\.md$"),
    "themes": re.compile(r"\.json$"),
}


# =============================================================================
# semver subset (npm specs and ranges)
# =============================================================================

_SEMVER_RE = re.compile(
    r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$"
)


def _valid(version: str | None) -> str | None:
    """``semver.valid`` for the accepted subset; returns the normalized version."""
    if not version:
        return None
    match = _SEMVER_RE.match(version.strip())
    if match is None:
        return None
    base = f"{int(match.group(1))}.{int(match.group(2))}.{int(match.group(3))}"
    prerelease = match.group(4)
    return f"{base}-{prerelease}" if prerelease else base


def _valid_range(version: str | None) -> str | None:
    """``semver.validRange`` for the range subset this module supports."""
    if not version:
        return None
    trimmed = version.strip()
    if not trimmed:
        return None
    if trimmed in ("*", "x", "latest"):
        return "*"
    alternatives = [part.strip() for part in trimmed.split("||")]
    for alternative in alternatives:
        if alternative in ("", "*", "x"):
            continue
        tokens = alternative.split()
        if _parse_range_set(tokens) is None:
            return None
    return trimmed


def _parse_loose(version: str) -> tuple[str, int] | None:
    """Parse a loose version (``1``, ``1.2``, ``1.2.3``, ``1.x``).

    Returns ``(padded version, wildcardLevel)`` or None when unparseable.
    """
    match = re.match(
        r"^v?(\d+|[xX*])(?:\.(\d+|[xX*]))?(?:\.(\d+|[xX*]))?(?:-([0-9A-Za-z.-]+))?$",
        version,
    )
    if match is None:
        return None
    parts = [match.group(1), match.group(2), match.group(3)]
    wildcard_level = 3
    padded: list[str] = []
    for index, part in enumerate(parts):
        if part is None or part in ("x", "X", "*"):
            if wildcard_level == 3:
                wildcard_level = index
            padded.append("0")
        else:
            padded.append(part)
    prerelease = match.group(4)
    full = f"{int(padded[0])}.{int(padded[1])}.{int(padded[2])}"
    if prerelease:
        full += f"-{prerelease}"
    return full, wildcard_level


def _cmp(left: str, right: str) -> int:
    """Compare two valid versions, low to high."""
    result = compare_package_versions(left, right)
    if result is not None:
        return result
    return 0 if left == right else (1 if left > right else -1)


def _bump(version: str, index: int) -> str:
    parts = [int(part) for part in version.split("-")[0].split(".")]
    parts[index] += 1
    for position in range(index + 1, 3):
        parts[position] = 0
    return f"{parts[0]}.{parts[1]}.{parts[2]}"


def _parse_range_set(tokens: list[str]) -> list[tuple[str, str]] | None:
    """Turn one ``||`` alternative into a list of ``(operator, version)`` bounds."""
    comparators: list[tuple[str, str]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        # Hyphen range: ``1.2 - 2.3``
        if index + 1 < len(tokens) and tokens[index + 1] == "-":
            lower = _parse_loose(token)
            upper_token = tokens[index + 2] if index + 2 < len(tokens) else "x"
            upper = _parse_loose(upper_token)
            if lower is None or upper is None:
                return None
            comparators.append((">=", lower[0]))
            if upper[1] == 0:
                # ``1.2 - x``: no upper bound.
                pass
            elif upper[1] < 3:
                # A partial upper bound excludes the next release at its last fixed level.
                comparators.append(("<", _bump(upper[0], upper[1] - 1)))
            else:
                comparators.append(("<=", upper[0]))
            index += 3
            continue

        operator = "="
        body = token
        for prefix in (">=", "<=", ">", "<", "="):
            if token.startswith(prefix):
                operator = prefix
                body = token[len(prefix) :]
                break

        if operator == "=" and body.startswith("^"):
            version = _parse_loose(body[1:])
            if version is None:
                return None
            base = version[0]
            parts = [int(part) for part in base.split("-")[0].split(".")]
            if parts[0] > 0:
                upper = f"{parts[0] + 1}.0.0"
            elif parts[1] > 0:
                upper = f"0.{parts[1] + 1}.0"
            else:
                upper = f"0.0.{parts[2] + 1}"
            comparators.append((">=", base))
            comparators.append(("<", upper))
        elif operator == "=" and body.startswith("~"):
            version = _parse_loose(body[1:])
            if version is None:
                return None
            comparators.append((">=", version[0]))
            level = body[1:].strip().count(".")
            comparators.append(("<", _bump(version[0], 0 if level == 0 else 1)))
        else:
            version = _parse_loose(body)
            if version is None:
                return None
            if version[1] == 0:
                # Wildcard range like ``*`` / ``x``: matches anything.
                pass
            elif version[1] < 3:
                # Wildcard range like ``1.x`` / ``1.2.x``.
                comparators.append((">=", version[0]))
                comparators.append(("<", _bump(version[0], version[1] - 1)))
            else:
                comparators.append((operator, version[0]))
        index += 1
    return comparators


def _satisfies(version: str, package_range: str) -> bool:
    """``semver.satisfies`` over the range subset."""
    validated = _valid(version)
    if validated is None:
        return False
    trimmed = package_range.strip()
    if trimmed in ("", "*", "x", "latest"):
        return True
    for alternative in trimmed.split("||"):
        tokens = alternative.strip().split()
        if not tokens:
            return True
        comparators = _parse_range_set(tokens)
        if comparators is None:
            return False
        if all(
            _comparator_matches(validated, operator, bound)
            for operator, bound in comparators
        ):
            return True
    return False


def _comparator_matches(version: str, operator: str, bound: str) -> bool:
    comparison = _cmp(version, bound)
    if operator == ">=":
        return comparison >= 0
    if operator == "<=":
        return comparison <= 0
    if operator == ">":
        return comparison > 0
    if operator == "<":
        return comparison < 0
    return comparison == 0


def _max_satisfying(versions: list[str], package_range: str) -> str | None:
    """``semver.maxSatisfying``."""
    candidates = [version for version in versions if _satisfies(version, package_range)]
    if not candidates:
        return None
    return max(candidates, key=cmp_to_key(_cmp))


def _rcompare(left: str, right: str) -> int:
    """``semver.rcompare``: descending order."""
    return -_cmp(left, right)


def _is_exact_npm_version(version: str | None) -> bool:
    return _valid(version) is not None


def _get_npm_version_range(version: str | None) -> str | None:
    return _valid_range(version) if version else None


# =============================================================================
# minimatch subset
# =============================================================================


def _minimatch_glob_to_regex(pattern: str) -> str:
    """Translate a minimatch pattern body to a regular expression."""
    out: list[str] = []
    index = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        if char == "*":
            if pattern[index : index + 2] == "**":
                if pattern[index : index + 3] == "**/":
                    out.append("(?:.*/)?")
                    index += 3
                    continue
                out.append(".*")
                index += 2
                continue
            out.append("[^/]*")
            index += 1
            continue
        if char == "?":
            out.append("[^/]")
            index += 1
            continue
        if char == "[":
            closing = pattern.find("]", index + 1)
            if closing != -1:
                inner = pattern[index + 1 : closing]
                if inner.startswith("!"):
                    inner = "^" + inner[1:]
                out.append(f"[{inner}]")
                index = closing + 1
                continue
            out.append(re.escape(char))
            index += 1
            continue
        out.append(re.escape(char))
        index += 1
    return "".join(out)


def _expand_braces(pattern: str) -> list[str]:
    match = re.search(r"\{([^{}]*)\}", pattern)
    if match is None:
        return [pattern]
    return [
        expanded
        for alternative in match.group(1).split(",")
        for expanded in _expand_braces(
            pattern[: match.start()] + alternative + pattern[match.end() :]
        )
    ]


def _minimatch(path: str, pattern: str) -> bool:
    """``minimatch(path, pattern)`` for the glob syntax used by seed manifests."""
    target = path.replace("\\", "/")
    for expanded in _expand_braces(pattern.replace("\\", "/")):
        if re.fullmatch(_minimatch_glob_to_regex(expanded), target) is not None:
            return True
    return False


# =============================================================================
# filesystem helpers
# =============================================================================


def get_env() -> dict[str, str]:
    """``process.env``，Linux 裸装环境下回退到 ``/proc/self/environ``。"""
    return get_process_env()


def get_home_dir() -> str:
    return os.environ.get("HOME") or os.path.expanduser("~")


def get_extension_temp_folder(agent_dir: str) -> str:
    temp_folder = os.path.join(agent_dir, "tmp", "extensions")
    os.makedirs(temp_folder, exist_ok=True, mode=0o700)
    os.chmod(temp_folder, 0o700)
    return temp_folder


def _entry_kind(entry: os.DirEntry[str]) -> tuple[bool, bool] | None:
    """Return ``(isDir, isFile)`` following symlinks; None for broken symlinks."""
    is_dir = entry.is_dir(follow_symlinks=False)
    is_file = entry.is_file(follow_symlinks=False)
    if entry.is_symlink():
        try:
            os.stat(entry.path)
        except OSError:
            return None
        return os.path.isdir(entry.path), os.path.isfile(entry.path)
    return is_dir, is_file


def _is_pattern(value: str) -> bool:
    return value.startswith(("!", "+", "-")) or "*" in value or "?" in value


def _is_override_pattern(value: str) -> bool:
    return value.startswith(("!", "+", "-"))


def _has_glob_pattern(value: str) -> bool:
    return "*" in value or "?" in value


def _split_patterns(entries: list[str]) -> dict[str, list[str]]:
    plain: list[str] = []
    patterns: list[str] = []
    for entry in entries:
        if _is_pattern(entry):
            patterns.append(entry)
        else:
            plain.append(entry)
    return {"plain": plain, "patterns": patterns}


def collect_files(
    dir: str,
    file_pattern: re.Pattern[str],
    skip_node_modules: bool = True,
    ignore_matcher: IgnoreMatcher | None = None,
    root_dir: str | None = None,
) -> list[str]:
    files: list[str] = []
    if not os.path.exists(dir):
        return files

    root = root_dir if root_dir is not None else dir
    ig = ignore_matcher if ignore_matcher is not None else IgnoreMatcher()
    add_ignore_rules(ig, dir, root)

    try:
        entries = list(os.scandir(dir))
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if skip_node_modules and entry.name == "node_modules":
                continue

            full_path = os.path.join(dir, entry.name)
            kind = _entry_kind(entry)
            if kind is None:
                continue
            is_dir, is_file = kind

            rel_path = to_posix_path(os.path.relpath(full_path, root))
            ignore_path = f"{rel_path}/" if is_dir else rel_path
            if ig.ignores(ignore_path):
                continue

            if is_dir:
                files.extend(
                    collect_files(full_path, file_pattern, skip_node_modules, ig, root)
                )
            elif is_file and file_pattern.search(entry.name):
                files.append(full_path)
    except OSError:
        # Ignore errors
        pass

    return files


def collect_skill_entries(
    dir: str,
    mode: SkillDiscoveryMode,
    ignore_matcher: IgnoreMatcher | None = None,
    root_dir: str | None = None,
) -> list[str]:
    entries: list[str] = []
    if not os.path.exists(dir):
        return entries

    root = root_dir if root_dir is not None else dir
    ig = ignore_matcher if ignore_matcher is not None else IgnoreMatcher()
    add_ignore_rules(ig, dir, root)

    try:
        dir_entries = list(os.scandir(dir))

        for entry in dir_entries:
            if entry.name != "SKILL.md":
                continue

            full_path = os.path.join(dir, entry.name)
            kind = _entry_kind(entry)
            if kind is None:
                continue
            is_file = kind[1]

            rel_path = to_posix_path(os.path.relpath(full_path, root))
            if is_file and not ig.ignores(rel_path):
                entries.append(full_path)
                return entries

        for entry in dir_entries:
            if entry.name.startswith("."):
                continue
            if entry.name == "node_modules":
                continue

            full_path = os.path.join(dir, entry.name)
            kind = _entry_kind(entry)
            if kind is None:
                continue
            is_dir, is_file = kind

            rel_path = to_posix_path(os.path.relpath(full_path, root))
            if (
                mode == "seed"
                and dir == root
                and is_file
                and entry.name.endswith(".md")
                and not ig.ignores(rel_path)
            ):
                entries.append(full_path)
                continue

            if not is_dir:
                continue
            if ig.ignores(f"{rel_path}/"):
                continue

            entries.extend(collect_skill_entries(full_path, mode, ig, root))
    except OSError:
        # Ignore errors
        pass

    return entries


def collect_auto_skill_entries(dir: str, mode: SkillDiscoveryMode) -> list[str]:
    return collect_skill_entries(dir, mode)


def find_git_repo_root(start_dir: str) -> str | None:
    dir = os.path.abspath(start_dir)
    while True:
        if os.path.exists(os.path.join(dir, ".git")):
            return dir
        parent = os.path.dirname(dir)
        if parent == dir:
            return None
        dir = parent


def collect_ancestor_agents_skill_dirs(start_dir: str) -> list[str]:
    skill_dirs: list[str] = []
    resolved_start_dir = os.path.abspath(start_dir)
    git_repo_root = find_git_repo_root(resolved_start_dir)

    dir = resolved_start_dir
    while True:
        skill_dirs.append(os.path.join(dir, ".agents", "skills"))
        if git_repo_root and dir == git_repo_root:
            break
        parent = os.path.dirname(dir)
        if parent == dir:
            break
        dir = parent

    return skill_dirs


def collect_auto_prompt_entries(dir: str) -> list[str]:
    entries: list[str] = []
    if not os.path.exists(dir):
        return entries

    ig = IgnoreMatcher()
    add_ignore_rules(ig, dir, dir)

    try:
        dir_entries = list(os.scandir(dir))
        for entry in dir_entries:
            if entry.name.startswith("."):
                continue
            if entry.name == "node_modules":
                continue

            full_path = os.path.join(dir, entry.name)
            kind = _entry_kind(entry)
            if kind is None:
                continue
            is_file = kind[1]

            rel_path = to_posix_path(os.path.relpath(full_path, dir))
            if ig.ignores(rel_path):
                continue

            if is_file and entry.name.endswith(".md"):
                entries.append(full_path)
    except OSError:
        # Ignore errors
        pass

    return entries


def collect_auto_theme_entries(dir: str) -> list[str]:
    entries: list[str] = []
    if not os.path.exists(dir):
        return entries

    ig = IgnoreMatcher()
    add_ignore_rules(ig, dir, dir)

    try:
        dir_entries = list(os.scandir(dir))
        for entry in dir_entries:
            if entry.name.startswith("."):
                continue
            if entry.name == "node_modules":
                continue

            full_path = os.path.join(dir, entry.name)
            kind = _entry_kind(entry)
            if kind is None:
                continue
            is_file = kind[1]

            rel_path = to_posix_path(os.path.relpath(full_path, dir))
            if ig.ignores(rel_path):
                continue

            if is_file and entry.name.endswith(".json"):
                entries.append(full_path)
    except OSError:
        # Ignore errors
        pass

    return entries


def read_seed_manifest_file(package_json_path: str) -> SeedManifest | None:
    try:
        with open(package_json_path, encoding="utf-8") as handle:
            pkg = json.load(handle)
        manifest = pkg.get("seed") if isinstance(pkg, dict) else None
        return manifest if isinstance(manifest, dict) else None
    except OSError, ValueError:
        return None


def resolve_extension_entries(dir: str) -> list[str] | None:
    package_json_path = os.path.join(dir, "package.json")
    if os.path.exists(package_json_path):
        manifest = read_seed_manifest_file(package_json_path)
        extensions = (manifest or {}).get("extensions")
        if isinstance(extensions, list) and extensions:
            entries: list[str] = []
            for ext_path in extensions:
                resolved_ext_path = os.path.abspath(os.path.join(dir, ext_path))
                if resolved_ext_path.endswith(".py") and os.path.exists(
                    resolved_ext_path
                ):
                    entries.append(resolved_ext_path)
            if entries:
                return entries

    index_py = os.path.join(dir, "index.py")
    if os.path.exists(index_py):
        return [index_py]

    return None


def collect_auto_extension_entries(dir: str) -> list[str]:
    entries: list[str] = []
    if not os.path.exists(dir):
        return entries

    # First check if this directory itself has explicit extension entries (package.json or index)
    root_entries = resolve_extension_entries(dir)
    if root_entries:
        return root_entries

    # Otherwise, discover extensions from directory contents
    ig = IgnoreMatcher()
    add_ignore_rules(ig, dir, dir)

    try:
        dir_entries = list(os.scandir(dir))
        for entry in dir_entries:
            if entry.name.startswith("."):
                continue
            if entry.name == "node_modules":
                continue

            full_path = os.path.join(dir, entry.name)
            kind = _entry_kind(entry)
            if kind is None:
                continue
            is_dir, is_file = kind

            rel_path = to_posix_path(os.path.relpath(full_path, dir))
            ignore_path = f"{rel_path}/" if is_dir else rel_path
            if ig.ignores(ignore_path):
                continue

            if is_file and entry.name.endswith(".py"):
                entries.append(full_path)
            elif is_dir:
                resolved_entries = resolve_extension_entries(full_path)
                if resolved_entries:
                    entries.extend(resolved_entries)
    except OSError:
        # Ignore errors
        pass

    return entries


def collect_resource_files(dir: str, resource_type: ResourceType) -> list[str]:
    """Collect resource files from a directory based on resource type.

    Extensions use smart discovery (index.py in sub dirs), others use recursive
    collection.
    """
    if resource_type == "skills":
        return collect_skill_entries(dir, "seed")
    if resource_type == "extensions":
        return collect_auto_extension_entries(dir)
    return collect_files(dir, FILE_PATTERNS[resource_type])


def matches_any_pattern(file_path: str, patterns: list[str], base_dir: str) -> bool:
    rel = to_posix_path(os.path.relpath(file_path, base_dir))
    name = os.path.basename(file_path)
    file_path_posix = to_posix_path(file_path)
    is_skill_file = name == "SKILL.md"
    parent_dir = os.path.dirname(file_path) if is_skill_file else None
    parent_rel = (
        to_posix_path(os.path.relpath(parent_dir, base_dir))
        if parent_dir is not None
        else None
    )
    parent_name = os.path.basename(parent_dir) if parent_dir is not None else None
    parent_dir_posix = to_posix_path(parent_dir) if parent_dir is not None else None

    for pattern in patterns:
        normalized_pattern = to_posix_path(pattern)
        if (
            _minimatch(rel, normalized_pattern)
            or _minimatch(name, normalized_pattern)
            or _minimatch(file_path_posix, normalized_pattern)
        ):
            return True
        if not is_skill_file:
            continue
        if (
            _minimatch(parent_rel or "", normalized_pattern)
            or _minimatch(parent_name or "", normalized_pattern)
            or _minimatch(parent_dir_posix or "", normalized_pattern)
        ):
            return True
    return False


def _normalize_exact_pattern(pattern: str) -> str:
    normalized = pattern[2:] if pattern.startswith(("./", ".\\")) else pattern
    return to_posix_path(normalized)


def matches_any_exact_pattern(
    file_path: str, patterns: list[str], base_dir: str
) -> bool:
    if not patterns:
        return False
    rel = to_posix_path(os.path.relpath(file_path, base_dir))
    name = os.path.basename(file_path)
    file_path_posix = to_posix_path(file_path)
    is_skill_file = name == "SKILL.md"
    parent_dir = os.path.dirname(file_path) if is_skill_file else None
    parent_rel = (
        to_posix_path(os.path.relpath(parent_dir, base_dir))
        if parent_dir is not None
        else None
    )
    parent_dir_posix = to_posix_path(parent_dir) if parent_dir is not None else None

    for pattern in patterns:
        normalized = _normalize_exact_pattern(pattern)
        if normalized in (rel, file_path_posix):
            return True
        if not is_skill_file:
            continue
        if normalized in (parent_rel, parent_dir_posix):
            return True
    return False


def get_override_patterns(entries: list[str]) -> list[str]:
    return [pattern for pattern in entries if pattern.startswith(("!", "+", "-"))]


def is_enabled_by_overrides(file_path: str, patterns: list[str], base_dir: str) -> bool:
    overrides = get_override_patterns(patterns)
    excludes = [pattern[1:] for pattern in overrides if pattern.startswith("!")]
    force_includes = [pattern[1:] for pattern in overrides if pattern.startswith("+")]
    force_excludes = [pattern[1:] for pattern in overrides if pattern.startswith("-")]

    enabled = True
    if excludes and matches_any_pattern(file_path, excludes, base_dir):
        enabled = False
    if force_includes and matches_any_exact_pattern(
        file_path, force_includes, base_dir
    ):
        enabled = True
    if force_excludes and matches_any_exact_pattern(
        file_path, force_excludes, base_dir
    ):
        enabled = False
    return enabled


def apply_patterns(
    all_paths: list[str], patterns: list[str], base_dir: str
) -> set[str]:
    """Apply patterns to paths and return a set of enabled paths.

    Pattern types:

    - Plain patterns: include matching paths
    - ``!pattern``: exclude matching paths
    - ``+path``: force-include exact path (overrides exclusions)
    - ``-path``: force-exclude exact path (overrides force-includes)
    """
    includes: list[str] = []
    excludes: list[str] = []
    force_includes: list[str] = []
    force_excludes: list[str] = []

    for pattern in patterns:
        if pattern.startswith("+"):
            force_includes.append(pattern[1:])
        elif pattern.startswith("-"):
            force_excludes.append(pattern[1:])
        elif pattern.startswith("!"):
            excludes.append(pattern[1:])
        else:
            includes.append(pattern)

    # Step 1: Apply includes (or all if no includes)
    if not includes:
        result = list(all_paths)
    else:
        result = [
            file_path
            for file_path in all_paths
            if matches_any_pattern(file_path, includes, base_dir)
        ]

    # Step 2: Apply excludes
    if excludes:
        result = [
            file_path
            for file_path in result
            if not matches_any_pattern(file_path, excludes, base_dir)
        ]

    # Step 3: Force-include (add back from allPaths, overriding exclusions)
    for file_path in all_paths:
        if file_path not in result and matches_any_exact_pattern(
            file_path, force_includes, base_dir
        ):
            result.append(file_path)

    # Step 4: Force-exclude (remove even if included or force-included)
    if force_excludes:
        result = [
            file_path
            for file_path in result
            if not matches_any_exact_pattern(file_path, force_excludes, base_dir)
        ]

    return set(result)


def resource_precedence_rank(m: PathMetadata) -> int:
    """Compute a numeric precedence rank for a resource based on its metadata.

    Lower rank = higher precedence. Used to sort resolved resources so that
    name-collision resolution ("first wins") produces the correct outcome.

    Precedence (highest to lowest):

    0. project + settings entry (source: "local", scope: "project")
    1. project + auto-discovered (source: "auto", scope: "project")
    2. user + settings entry (source: "local", scope: "user")
    3. user + auto-discovered (source: "auto", scope: "user")
    4. package resource (origin: "package")
    """
    if m.get("origin") == "package":
        return 4
    scope_base = 0 if m.get("scope") == "project" else 2
    return scope_base + (0 if m.get("source") == "local" else 1)


ResourceAccumulator = dict[str, dict[str, dict[str, Any]]]


def get_package_manager_name(npm_command: dict[str, Any]) -> str:
    """从 npm 命令配置推断实际包管理器名称。"""
    command_parts: list[str] = [npm_command["command"], *npm_command["args"]]
    separator_index = (
        len(command_parts) - 1 - command_parts[::-1].index("--")
        if "--" in command_parts
        else -1
    )
    package_manager_command = (
        command_parts[separator_index + 1]
        if separator_index >= 0
        else npm_command["command"]
    )
    return (
        re.sub(
            r"\.(cmd|exe)$",
            "",
            os.path.basename(package_manager_command),
            flags=re.IGNORECASE,
        )
        if package_manager_command
        else ""
    )

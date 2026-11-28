"""插件页使用的技能与扩展清单及管理操作。

桌面端通过 RPC 调用本模块：列表来自 ``DefaultPackageManager.resolve()`` 的
``ResolvedResource``（含被禁用的资源），启用状态写入 settings 的
``skills`` / ``extensions`` 覆盖项。删除只作用于自动发现目录中的文件；
通过 settings 显式添加的路径仅从设置中移除，避免误删用户自己的文件。
"""

import os
import re
import shutil
from typing import Any, Literal, TypedDict, cast

from agent.harness.frontmatter import parse_frontmatter
from coding_agent.config import CONFIG_DIR_NAME
from coding_agent.core.package_manager import (
    MissingSourceAction,
    PathMetadata,
    ResolvedResource,
    collect_ancestor_agents_skill_dirs,
)
from coding_agent.core.resource_loader import DefaultResourceLoader
from coding_agent.core.settings_manager import SettingsManager
from coding_agent.core.skills import MAX_NAME_LENGTH
from coding_agent.utils.paths import canonicalize_path, resolve_path, to_posix_path

ResourceScope = Literal["global", "project"]
ResourceSource = Literal["auto", "custom", "package"]
ResourceKind = Literal["skill", "extension"]

_SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_OVERRIDE_PREFIXES = ("!", "+", "-")


class PluginSkill(TypedDict):
    """技能清单的一行。"""

    name: str
    description: str
    path: str
    scope: ResourceScope
    source: ResourceSource
    enabled: bool
    removable: bool


class PluginExtension(TypedDict):
    """扩展清单的一行。"""

    name: str
    path: str
    scope: ResourceScope
    source: ResourceSource
    enabled: bool
    removable: bool


class PluginList(TypedDict):
    """``list_plugins`` 的响应数据。"""

    skills: list[PluginSkill]
    extensions: list[PluginExtension]


async def _skip_missing(_source: str) -> MissingSourceAction:
    """列出资源时跳过缺失的包，不触发安装。"""
    return "skip"


def _scope(metadata: PathMetadata) -> ResourceScope:
    return "project" if metadata.get("scope") == "project" else "global"


def _source(metadata: PathMetadata) -> ResourceSource:
    if metadata.get("origin") == "package":
        return "package"
    if metadata.get("source") == "auto":
        return "auto"
    return "custom"


def _read_frontmatter(file_path: str) -> dict[str, Any]:
    try:
        with open(file_path, encoding="utf-8") as handle:
            return parse_frontmatter(handle.read()).frontmatter
    except OSError, UnicodeError:
        return {}


def _skill_display(file_path: str) -> tuple[str, str]:
    """返回技能名称与描述；缺少 frontmatter 时退回目录名和占位描述。"""
    frontmatter = _read_frontmatter(file_path)
    raw_name = frontmatter.get("name")
    raw_description = frontmatter.get("description")
    name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
    description = (
        raw_description.strip()
        if isinstance(raw_description, str) and raw_description.strip()
        else "（无描述）"
    )
    if name is None:
        base = os.path.basename(file_path)
        if base == "SKILL.md":
            name = os.path.basename(os.path.dirname(file_path))
        else:
            name = os.path.splitext(base)[0]
    return name, description


def _extension_display(file_path: str) -> str:
    base = os.path.basename(file_path)
    if base == "index.py":
        return os.path.basename(os.path.dirname(file_path))
    if base.endswith(".py"):
        return base[: -len(".py")]
    return base


def _sort_key(scope: ResourceScope, name: str, path: str) -> tuple[int, str, str]:
    return (0 if scope == "global" else 1, name.casefold(), path)


async def list_plugin_resources(loader: DefaultResourceLoader) -> PluginList:
    """列出全局与项目技能、扩展，包含当前被禁用的资源。"""
    resolved = await loader.packageManager.resolve(on_missing=_skip_missing)
    skills: list[PluginSkill] = []
    for resource in resolved["skills"]:
        metadata = resource["metadata"]
        name, description = _skill_display(resource["path"])
        source = _source(metadata)
        skills.append(
            {
                "name": name,
                "description": description,
                "path": resource["path"],
                "scope": _scope(metadata),
                "source": source,
                "enabled": resource["enabled"],
                "removable": source != "package",
            }
        )
    skills.sort(key=lambda item: _sort_key(item["scope"], item["name"], item["path"]))

    extensions: list[PluginExtension] = []
    for resource in resolved["extensions"]:
        metadata = resource["metadata"]
        source = _source(metadata)
        extensions.append(
            {
                "name": _extension_display(resource["path"]),
                "path": resource["path"],
                "scope": _scope(metadata),
                "source": source,
                "enabled": resource["enabled"],
                "removable": source != "package",
            }
        )
    extensions.sort(
        key=lambda item: _sort_key(item["scope"], item["name"], item["path"])
    )

    return {"skills": skills, "extensions": extensions}


def _find_resource(
    resources: list[ResolvedResource], path: str
) -> ResolvedResource | None:
    target = canonicalize_path(path)
    for resource in resources:
        if canonicalize_path(resource["path"]) == target:
            return resource
    return None


def _resource_key(kind: ResourceKind) -> str:
    return "skills" if kind == "skill" else "extensions"


def _settings_entries(
    settings_manager: SettingsManager, kind: ResourceKind, scope: ResourceScope
) -> list[str]:
    settings = (
        settings_manager.get_project_settings()
        if scope == "project"
        else settings_manager.get_global_settings()
    )
    value = settings.get(_resource_key(kind))
    if not isinstance(value, list):
        return []
    return [entry for entry in value if isinstance(entry, str)]


def _write_settings_entries(
    settings_manager: SettingsManager,
    kind: ResourceKind,
    scope: ResourceScope,
    entries: list[str],
) -> None:
    if kind == "skill":
        if scope == "project":
            settings_manager.set_project_skill_paths(entries)
        else:
            settings_manager.set_skill_paths(entries)
        return
    if scope == "project":
        settings_manager.set_project_extension_paths(entries)
    else:
        settings_manager.set_extension_paths(entries)


def _override_path(resource_path: str) -> str:
    return to_posix_path(os.path.abspath(resource_path))


def _override_variants(resource_path: str) -> set[str]:
    """返回精确匹配该资源所需的覆盖值（技能同时匹配文件与父目录）。"""
    absolute = _override_path(resource_path)
    variants = {absolute, to_posix_path(canonicalize_path(resource_path))}
    if os.path.basename(resource_path) == "SKILL.md":
        parent = os.path.dirname(resource_path)
        variants.add(to_posix_path(os.path.abspath(parent)))
        variants.add(to_posix_path(canonicalize_path(parent)))
    return variants


def _strip_override(entry: str) -> str:
    raw = entry[1:]
    if raw.startswith(("./", ".\\")):
        raw = raw[2:]
    return to_posix_path(raw)


def _matches_override(entry: str, resource_path: str) -> bool:
    return _strip_override(entry) in _override_variants(resource_path)


def _set_enabled_in_entries(
    entries: list[str], resource_path: str, enabled: bool
) -> list[str]:
    variants = _override_variants(resource_path)
    kept = [
        entry
        for entry in entries
        if not (entry.startswith(("+", "-")) and _strip_override(entry) in variants)
    ]
    absolute = _override_path(resource_path)
    if enabled:
        kept.append("+" + absolute)
    else:
        kept.append("-" + absolute)
    return kept


async def set_plugin_resource_enabled(
    loader: DefaultResourceLoader,
    settings_manager: SettingsManager,
    kind: ResourceKind,
    path: str,
    enabled: bool,
) -> None:
    """切换资源的启用状态；包提供的资源不支持单独切换。"""
    resolved = await loader.packageManager.resolve(on_missing=_skip_missing)
    key = _resource_key(kind)
    resource = _find_resource(cast(list[ResolvedResource], resolved[key]), path)
    if resource is None:
        raise RuntimeError("找不到要修改的资源")
    metadata = resource["metadata"]
    if metadata.get("origin") == "package":
        raise RuntimeError("包提供的资源不能单独启用或禁用")
    scope = _scope(metadata)
    entries = _settings_entries(settings_manager, kind, scope)
    next_entries = _set_enabled_in_entries(entries, resource["path"], enabled)
    if next_entries == entries:
        return
    _write_settings_entries(settings_manager, kind, scope, next_entries)


def _is_within(target: str, root: str) -> bool:
    return target == root or target.startswith(root + os.sep)


def _under_any(target: str, roots: list[str]) -> bool:
    return any(_is_within(target, root) for root in roots)


def _skill_roots(loader: DefaultResourceLoader) -> list[str]:
    roots = [
        os.path.join(loader.agentDir, "skills"),
        os.path.join(loader.cwd, CONFIG_DIR_NAME, "skills"),
        os.path.join(os.path.expanduser("~"), ".agents", "skills"),
        *collect_ancestor_agents_skill_dirs(loader.cwd),
    ]
    return _canonical_roots(roots)


def _extension_roots(loader: DefaultResourceLoader) -> list[str]:
    roots = [
        os.path.join(loader.agentDir, "extensions"),
        os.path.join(loader.cwd, CONFIG_DIR_NAME, "extensions"),
    ]
    return _canonical_roots(roots)


def _canonical_roots(roots: list[str]) -> list[str]:
    unique: list[str] = []
    for root in roots:
        resolved = canonicalize_path(os.path.abspath(root))
        if resolved not in unique:
            unique.append(resolved)
    return unique


def _base_dir(loader: DefaultResourceLoader, scope: ResourceScope) -> str:
    if scope == "project":
        return os.path.join(loader.cwd, CONFIG_DIR_NAME)
    return loader.agentDir


def _remove_path(target: str) -> None:
    # 符号链接只删除链接本身，避免顺着链接删掉根目录之外的真实文件。
    if os.path.islink(target):
        os.remove(target)
        return
    if os.path.isdir(target):
        shutil.rmtree(target)
    elif os.path.exists(target):
        os.remove(target)


def _delete_auto_skill(file_path: str, roots: list[str]) -> None:
    absolute = os.path.abspath(file_path)
    if not _under_any(canonicalize_path(absolute), roots):
        raise RuntimeError("拒绝删除技能目录之外的路径")
    target = absolute
    if os.path.basename(absolute) == "SKILL.md":
        parent = os.path.dirname(absolute)
        # 根目录下的 SKILL.md 只删除文件，不能删除整个技能根目录。
        if canonicalize_path(parent) not in roots:
            target = parent
    _remove_path(target)


def _delete_auto_extension(file_path: str, roots: list[str]) -> None:
    absolute = os.path.abspath(file_path)
    if not _under_any(canonicalize_path(absolute), roots):
        raise RuntimeError("拒绝删除扩展目录之外的路径")
    target = absolute
    parent = os.path.dirname(absolute)
    if os.path.basename(absolute) == "index.py" and any(
        canonicalize_path(os.path.dirname(parent)) == root for root in roots
    ):
        target = parent
    _remove_path(target)


def _remove_entries_for_resource(
    entries: list[str],
    base_dir: str,
    resource_path: str,
) -> list[str]:
    target = canonicalize_path(resource_path)
    kept: list[str] = []
    for entry in entries:
        if entry.startswith(_OVERRIDE_PREFIXES):
            if _matches_override(entry, resource_path):
                continue
            kept.append(entry)
            continue
        resolved = canonicalize_path(resolve_path(entry, base_dir, {"trim": True}))
        if resolved == target or (
            os.path.isdir(resolved) and _is_within(target, resolved)
        ):
            continue
        kept.append(entry)
    return kept


def _detach_custom_resource(
    loader: DefaultResourceLoader,
    settings_manager: SettingsManager,
    kind: ResourceKind,
    resource: ResolvedResource,
) -> None:
    scope = _scope(resource["metadata"])
    entries = _settings_entries(settings_manager, kind, scope)
    next_entries = _remove_entries_for_resource(
        entries, _base_dir(loader, scope), resource["path"]
    )
    if next_entries != entries:
        _write_settings_entries(settings_manager, kind, scope, next_entries)


def _cleanup_overrides(
    settings_manager: SettingsManager,
    kind: ResourceKind,
    scope: ResourceScope,
    resource_path: str,
) -> None:
    entries = _settings_entries(settings_manager, kind, scope)
    next_entries = [
        entry
        for entry in entries
        if not (
            entry.startswith(_OVERRIDE_PREFIXES)
            and _matches_override(entry, resource_path)
        )
    ]
    if next_entries != entries:
        _write_settings_entries(settings_manager, kind, scope, next_entries)


async def delete_plugin_resource(
    loader: DefaultResourceLoader,
    settings_manager: SettingsManager,
    kind: ResourceKind,
    path: str,
) -> None:
    """删除自动发现目录中的资源，或从 settings 中移除显式添加的路径。"""
    resolved = await loader.packageManager.resolve(on_missing=_skip_missing)
    key = _resource_key(kind)
    resource = _find_resource(cast(list[ResolvedResource], resolved[key]), path)
    if resource is None:
        raise RuntimeError("找不到要删除的资源")
    metadata = resource["metadata"]
    if metadata.get("origin") == "package":
        raise RuntimeError("包提供的资源不能单独删除")
    scope = _scope(metadata)
    if metadata.get("source") == "auto":
        if kind == "skill":
            _delete_auto_skill(resource["path"], _skill_roots(loader))
        else:
            _delete_auto_extension(resource["path"], _extension_roots(loader))
        _cleanup_overrides(settings_manager, kind, scope, resource["path"])
        return
    _detach_custom_resource(loader, settings_manager, kind, resource)


def _skill_source_metadata(source_path: str) -> tuple[dict[str, Any], str, bool]:
    """返回 frontmatter、默认名称与来源是否为单文件。"""
    if os.path.isdir(source_path):
        skill_file = os.path.join(source_path, "SKILL.md")
        if not os.path.isfile(skill_file):
            raise RuntimeError("所选文件夹缺少 SKILL.md")
        return _read_frontmatter(skill_file), os.path.basename(source_path), False
    if os.path.isfile(source_path) and source_path.endswith(".md"):
        return (
            _read_frontmatter(source_path),
            os.path.splitext(os.path.basename(source_path))[0],
            True,
        )
    raise RuntimeError("请选择包含 SKILL.md 的文件夹或 Markdown 文件")


def _validate_skill_metadata(
    frontmatter: dict[str, Any], fallback_name: str
) -> tuple[str, str]:
    raw_name = frontmatter.get("name")
    name = (
        raw_name.strip()
        if isinstance(raw_name, str) and raw_name.strip()
        else fallback_name
    )
    description = frontmatter.get("description")
    if not isinstance(description, str) or not description.strip():
        raise RuntimeError("SKILL.md 缺少 description")
    if len(name) > MAX_NAME_LENGTH:
        raise RuntimeError(f"技能名称超过 {MAX_NAME_LENGTH} 个字符")
    if not _SKILL_NAME_RE.match(name):
        raise RuntimeError("技能名称只能包含小写字母、数字和单个连字符")
    return name, description.strip()


async def add_skill_resource(
    loader: DefaultResourceLoader, scope: ResourceScope, source_path: str
) -> None:
    """把所选文件夹或 Markdown 文件复制到全局/项目的技能目录。"""
    source = os.path.abspath(source_path)
    if not os.path.exists(source):
        raise RuntimeError("所选路径不存在")
    frontmatter, fallback_name, single_file = _skill_source_metadata(source)
    name, _description = _validate_skill_metadata(frontmatter, fallback_name)
    root = (
        os.path.join(loader.agentDir, "skills")
        if scope == "global"
        else os.path.join(loader.cwd, CONFIG_DIR_NAME, "skills")
    )
    target = os.path.join(root, name)
    if os.path.exists(target):
        raise RuntimeError(f"技能「{name}」已经存在")
    os.makedirs(root, exist_ok=True)
    try:
        if single_file:
            os.makedirs(target)
            shutil.copy2(source, os.path.join(target, "SKILL.md"))
        else:
            shutil.copytree(
                source,
                target,
                ignore=shutil.ignore_patterns(
                    ".git", "__pycache__", "node_modules", ".DS_Store"
                ),
            )
    except OSError:
        if os.path.isdir(target):
            shutil.rmtree(target, ignore_errors=True)
        raise

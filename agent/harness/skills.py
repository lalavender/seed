"""加载与校验 SKILL.md 资源。"""

import re
from collections.abc import Callable
from typing import Any

from .file_kind import ResourceDiagnostic, resolve_file_kind
from .frontmatter import parse_frontmatter
from .ignore import IgnoreMatcher
from .types import ExecutionEnv, Skill
from .utils.env_path import (
    basename_env_path,
    dirname_env_path,
    join_env_path,
    relative_env_path,
)

MAX_NAME_LENGTH = 64
MAX_DESCRIPTION_LENGTH = 1024
IGNORE_FILE_NAMES = [".gitignore", ".ignore", ".fdignore"]

SkillDiagnostic = ResourceDiagnostic


def format_skill_invocation(
    skill: Skill, additional_instructions: str | None = None
) -> str:
    """格式化 skill 调用 prompt，可选地追加用户指令。"""
    skill_block = (
        f'<skill name="{skill["name"]}" location="{skill["filePath"]}">\n'
        f"References are relative to {dirname_env_path(skill['filePath'])}.\n\n"
        f"{skill['content']}\n</skill>"
    )
    return (
        f"{skill_block}\n\n{additional_instructions}"
        if additional_instructions
        else skill_block
    )


async def load_skills(
    env: ExecutionEnv,
    dirs: str | list[str],
) -> dict[str, list]:
    """从一或多个目录加载 skills。

    递归遍历目录，加载 ``SKILL.md`` 文件，把根目录下的 ``.md`` 文件直接作为
    skill 加载，遵守 ignore 文件，并对无效的 skill 文件返回诊断信息。缺失的
    输入目录会被跳过。
    """
    skills: list[Any] = []
    diagnostics: list[SkillDiagnostic] = []
    for directory in dirs if isinstance(dirs, list) else [dirs]:
        root_info_result = await env.file_info(directory)
        if root_info_result["ok"] is not True:
            if root_info_result["error"].code != "not_found":
                diagnostics.append(
                    {
                        "type": "warning",
                        "code": "file_info_failed",
                        "message": str(root_info_result["error"]),
                        "path": directory,
                    }
                )
            continue
        root_info = root_info_result["value"]
        if (await resolve_file_kind(env, root_info, diagnostics)) != "directory":
            continue
        result = await load_skills_from_dir_internal(
            env, root_info["path"], True, IgnoreMatcher(), root_info["path"]
        )
        skills.extend(result["skills"])
        diagnostics.extend(result["diagnostics"])
    return {"skills": skills, "diagnostics": diagnostics}


async def load_sourced_skills(
    env: ExecutionEnv,
    inputs: list[dict[str, Any]],
    map_skill: Callable[[Any, Any], Any] | None = None,
) -> dict[str, list]:
    """从带来源标记的目录加载 skills。

    source 值被原样保留，并附加到每个已加载的 skill 与诊断信息上。agent 包
    不解释 source 值；来源形态由应用自行定义。
    """
    skills: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    for item in inputs:
        result = await load_skills(env, item["path"])
        for skill in result["skills"]:
            skills.append(
                {
                    "skill": map_skill(skill, item["source"]) if map_skill else skill,
                    "source": item["source"],
                }
            )
        for diagnostic in result["diagnostics"]:
            diagnostics.append({**diagnostic, "source": item["source"]})
    return {"skills": skills, "diagnostics": diagnostics}


async def load_skills_from_dir_internal(
    env: ExecutionEnv,
    directory: str,
    include_root_files: bool,
    ignore_matcher: IgnoreMatcher,
    root_dir: str,
) -> dict[str, list]:
    """递归加载目录内的 skills。"""
    skills: list[Any] = []
    diagnostics: list[SkillDiagnostic] = []

    dir_info_result = await env.file_info(directory)
    if dir_info_result["ok"] is not True:
        if dir_info_result["error"].code != "not_found":
            diagnostics.append(
                {
                    "type": "warning",
                    "code": "file_info_failed",
                    "message": str(dir_info_result["error"]),
                    "path": directory,
                }
            )
        return {"skills": skills, "diagnostics": diagnostics}
    dir_info = dir_info_result["value"]
    if (await resolve_file_kind(env, dir_info, diagnostics)) != "directory":
        return {"skills": skills, "diagnostics": diagnostics}

    await add_ignore_rules(env, ignore_matcher, directory, root_dir, diagnostics)

    entries_result = await env.list_dir(directory)
    if entries_result["ok"] is not True:
        diagnostics.append(
            {
                "type": "warning",
                "code": "list_failed",
                "message": str(entries_result["error"]),
                "path": directory,
            }
        )
        return {"skills": skills, "diagnostics": diagnostics}
    entries = entries_result["value"]

    for entry in entries:
        if entry["name"] != "SKILL.md":
            continue
        full_path = entry["path"]
        kind = await resolve_file_kind(env, entry, diagnostics)
        if kind != "file":
            continue
        rel_path = relative_env_path(root_dir, full_path)
        if ignore_matcher.ignores(rel_path):
            continue

        result = await load_skill_from_file(env, full_path)
        if result["skill"]:
            skills.append(result["skill"])
        diagnostics.extend(result["diagnostics"])
        return {"skills": skills, "diagnostics": diagnostics}

    for entry in sorted(entries, key=lambda item: item["name"]):
        if entry["name"].startswith(".") or entry["name"] == "node_modules":
            continue
        full_path = entry["path"]
        kind = await resolve_file_kind(env, entry, diagnostics)
        if not kind:
            continue

        rel_path = relative_env_path(root_dir, full_path)
        ignore_path = f"{rel_path}/" if kind == "directory" else rel_path
        if ignore_matcher.ignores(ignore_path):
            continue

        if kind == "directory":
            result = await load_skills_from_dir_internal(
                env, full_path, False, ignore_matcher, root_dir
            )
            skills.extend(result["skills"])
            diagnostics.extend(result["diagnostics"])
            continue

        if (
            kind != "file"
            or not include_root_files
            or not entry["name"].endswith(".md")
        ):
            continue
        result = await load_skill_from_file(env, full_path)
        if result["skill"]:
            skills.append(result["skill"])
        diagnostics.extend(result["diagnostics"])

    return {"skills": skills, "diagnostics": diagnostics}


async def add_ignore_rules(
    env: ExecutionEnv,
    ig: IgnoreMatcher,
    directory: str,
    root_dir: str,
    diagnostics: list[SkillDiagnostic],
) -> None:
    """读取目录下的 ignore 文件并加入匹配器。"""
    relative_dir = relative_env_path(root_dir, directory)
    prefix = f"{relative_dir}/" if relative_dir else ""

    for filename in IGNORE_FILE_NAMES:
        ignore_path = join_env_path(directory, filename)
        info = await env.file_info(ignore_path)
        if info["ok"] is not True:
            if info["error"].code != "not_found":
                diagnostics.append(
                    {
                        "type": "warning",
                        "code": "file_info_failed",
                        "message": str(info["error"]),
                        "path": ignore_path,
                    }
                )
            continue
        if info["value"]["kind"] != "file":
            continue
        content = await env.read_text_file(ignore_path)
        if content["ok"] is not True:
            diagnostics.append(
                {
                    "type": "warning",
                    "code": "read_failed",
                    "message": str(content["error"]),
                    "path": ignore_path,
                }
            )
            continue
        patterns = [
            pattern
            for pattern in (
                prefix_ignore_pattern(line, prefix)
                for line in re.split(r"\r?\n", content["value"])
            )
            if pattern
        ]
        if patterns:
            ig.add(patterns)


def prefix_ignore_pattern(line: str, prefix: str) -> str | None:
    """给 ignore 模式加上目录前缀并处理取反。"""
    trimmed = line.strip()
    if not trimmed:
        return None
    if trimmed.startswith("#") and not trimmed.startswith("\\#"):
        return None

    pattern = line
    negated = False
    if pattern.startswith("!"):
        negated = True
        pattern = pattern[1:]
    elif pattern.startswith("\\!"):
        pattern = pattern[1:]
    pattern = pattern.removeprefix("/")
    prefixed = f"{prefix}{pattern}" if prefix else pattern
    return f"!{prefixed}" if negated else prefixed


async def load_skill_from_file(
    env: ExecutionEnv,
    file_path: str,
) -> dict[str, Any]:
    """读取单个 SKILL.md，返回 skill 或诊断。"""
    diagnostics: list[SkillDiagnostic] = []
    raw_content = await env.read_text_file(file_path)
    if raw_content["ok"] is not True:
        diagnostics.append(
            {
                "type": "warning",
                "code": "read_failed",
                "message": str(raw_content["error"]),
                "path": file_path,
            }
        )
        return {"skill": None, "diagnostics": diagnostics}

    parsed = parse_frontmatter(raw_content["value"])
    frontmatter = parsed.frontmatter
    body = parsed.body
    skill_dir = dirname_env_path(file_path)
    parent_dir_name = basename_env_path(skill_dir)
    description = (
        frontmatter.get("description")
        if isinstance(frontmatter.get("description"), str)
        else None
    )

    for error in validate_description(description):
        diagnostics.append(
            {
                "type": "warning",
                "code": "invalid_metadata",
                "message": error,
                "path": file_path,
            }
        )

    frontmatter_name = (
        frontmatter.get("name") if isinstance(frontmatter.get("name"), str) else None
    )
    name = frontmatter_name or parent_dir_name
    for error in validate_name(name, parent_dir_name):
        diagnostics.append(
            {
                "type": "warning",
                "code": "invalid_metadata",
                "message": error,
                "path": file_path,
            }
        )

    if not description or description.strip() == "":
        return {"skill": None, "diagnostics": diagnostics}

    return {
        "skill": {
            "name": name,
            "description": description,
            "content": body,
            "filePath": file_path,
            "disableModelInvocation": frontmatter.get("disable-model-invocation")
            is True,
        },
        "diagnostics": diagnostics,
    }


def validate_name(name: str, parent_dir_name: str) -> list[str]:
    """校验 skill 名称格式。"""
    errors: list[str] = []
    if name != parent_dir_name:
        errors.append(
            f'name "{name}" does not match parent directory "{parent_dir_name}"'
        )
    if len(name) > MAX_NAME_LENGTH:
        errors.append(f"name exceeds {MAX_NAME_LENGTH} characters ({len(name)})")
    if not re.match(r"^[a-z0-9-]+$", name):
        errors.append(
            "name contains invalid characters (must be lowercase a-z, 0-9, hyphens only)"
        )
    if name.startswith("-") or name.endswith("-"):
        errors.append("name must not start or end with a hyphen")
    if "--" in name:
        errors.append("name must not contain consecutive hyphens")
    return errors


def validate_description(description: str | None) -> list[str]:
    """校验 skill 描述存在且长度合法。"""
    errors: list[str] = []
    if not description or description.strip() == "":
        errors.append("description is required")
    elif len(description) > MAX_DESCRIPTION_LENGTH:
        errors.append(
            f"description exceeds {MAX_DESCRIPTION_LENGTH} characters ({len(description)})"
        )
    return errors

"""Coding-agent skill discovery and prompt formatting.

``ignore`` is replaced by ``agent.harness._ignore.IgnoreMatcher`` (the port's
gitignore-style matcher) and ``node:fs`` by :mod:`os`/:mod:`stat`.
"""

import os
import re
from typing import TYPE_CHECKING, Any, Required, TypedDict

from agent.harness.frontmatter import parse_frontmatter
from agent.harness.ignore import IgnoreMatcher
from coding_agent.config import CONFIG_DIR_NAME, get_agent_dir
from coding_agent.core.gitignore import add_ignore_rules
from coding_agent.core.source_info import create_synthetic_source_info
from coding_agent.utils.paths import canonicalize_path, resolve_path, to_posix_path

if TYPE_CHECKING:
    from coding_agent.core.diagnostics import ResourceDiagnostic
    from coding_agent.core.source_info import SourceInfo


#: Max name length per spec
MAX_NAME_LENGTH = 64

#: Max description length per spec
MAX_DESCRIPTION_LENGTH = 1024


SkillFrontmatter = TypedDict(
    "SkillFrontmatter",
    {"name": str, "description": str, "disable-model-invocation": bool},
    total=False,
)


class Skill(TypedDict, total=False):
    name: Required[str]
    description: Required[str]
    filePath: Required[str]
    baseDir: Required[str]
    sourceInfo: Required[SourceInfo]
    disableModelInvocation: bool


class LoadSkillsResult(TypedDict, total=False):
    skills: Required[list[Skill]]
    diagnostics: Required[list[ResourceDiagnostic]]


class LoadSkillsFromDirOptions(TypedDict, total=False):
    """Directory to scan for skills and the source identifier for them."""

    dir: str
    source: str


class LoadSkillsOptions(TypedDict, total=False):
    #: Working directory for project-local skills.
    cwd: str
    #: Agent config directory for global skills.
    agentDir: str
    #: Explicit skill paths (files or directories).
    skillPaths: list[str]
    #: Include default skills directories.
    includeDefaults: bool


def _resolve(*parts: str) -> str:
    """``path.resolve(...parts)`` without following symlinks."""
    return os.path.abspath(os.path.join(*parts))


def _validate_name(name: str) -> list[str]:
    """Validate skill name per Agent Skills spec (empty list when valid)."""
    errors: list[str] = []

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


def _validate_description(description: str | None) -> list[str]:
    """Validate description per Agent Skills spec."""
    errors: list[str] = []

    if not description or description.strip() == "":
        errors.append("description is required")
    elif len(description) > MAX_DESCRIPTION_LENGTH:
        errors.append(
            f"description exceeds {MAX_DESCRIPTION_LENGTH} characters ({len(description)})"
        )

    return errors


def _create_skill_source_info(file_path: str, base_dir: str, source: str) -> SourceInfo:
    if source == "user":
        return create_synthetic_source_info(
            file_path,
            {
                "source": "local",
                "scope": "user",
                "baseDir": base_dir,
            },
        )
    if source == "project":
        return create_synthetic_source_info(
            file_path,
            {
                "source": "local",
                "scope": "project",
                "baseDir": base_dir,
            },
        )
    if source == "path":
        return create_synthetic_source_info(
            file_path,
            {
                "source": "local",
                "baseDir": base_dir,
            },
        )
    return create_synthetic_source_info(
        file_path, {"source": source, "baseDir": base_dir}
    )


def _entry_kind(entry: os.DirEntry[str]) -> tuple[bool, bool] | None:
    """Return ``(isDirectory, isFile)`` like ``Dirent``, following symlinks."""
    is_directory = entry.is_dir(follow_symlinks=False)
    is_file = entry.is_file(follow_symlinks=False)
    if entry.is_symlink():
        try:
            os.stat(entry.path)
        except OSError:
            return None
        return os.path.isdir(entry.path), os.path.isfile(entry.path)
    return is_directory, is_file


def _load_skills_from_dir_internal(
    dir: str,
    source: str,
    include_root_files: bool,
    ignore_matcher: IgnoreMatcher | None = None,
    root_dir: str | None = None,
) -> LoadSkillsResult:
    skills: list[Skill] = []
    diagnostics: list[ResourceDiagnostic] = []

    if not os.path.exists(dir):
        return {"skills": skills, "diagnostics": diagnostics}

    root = root_dir if root_dir is not None else dir
    ig = ignore_matcher if ignore_matcher is not None else IgnoreMatcher()
    add_ignore_rules(ig, dir, root)

    try:
        entries = list(os.scandir(dir))

        for entry in entries:
            if entry.name != "SKILL.md":
                continue

            full_path = os.path.join(dir, entry.name)

            kind = _entry_kind(entry)
            if kind is None:
                continue
            is_file = kind[1]

            rel_path = to_posix_path(os.path.relpath(full_path, root))
            if not is_file or ig.ignores(rel_path):
                continue

            result = _load_skill_from_file(full_path, source)
            if result["skill"]:
                skills.append(result["skill"])
            diagnostics.extend(result["diagnostics"])
            return {"skills": skills, "diagnostics": diagnostics}

        for entry in entries:
            if entry.name.startswith("."):
                continue

            # Skip node_modules to avoid scanning dependencies
            if entry.name == "node_modules":
                continue

            full_path = os.path.join(dir, entry.name)

            # For symlinks, check what they point to and follow them
            kind = _entry_kind(entry)
            if kind is None:
                continue
            is_directory, is_file = kind

            rel_path = to_posix_path(os.path.relpath(full_path, root))
            ignore_path = f"{rel_path}/" if is_directory else rel_path
            if ig.ignores(ignore_path):
                continue

            if is_directory:
                sub_result = _load_skills_from_dir_internal(
                    full_path, source, False, ig, root
                )
                skills.extend(sub_result["skills"])
                diagnostics.extend(sub_result["diagnostics"])
                continue

            if not is_file or not include_root_files or not entry.name.endswith(".md"):
                continue
            result = _load_skill_from_file(full_path, source)
            if result["skill"]:
                skills.append(result["skill"])
            diagnostics.extend(result["diagnostics"])
    except OSError:
        pass

    return {"skills": skills, "diagnostics": diagnostics}


def _load_skill_from_file(file_path: str, source: str) -> dict[str, Any]:
    diagnostics: list[ResourceDiagnostic] = []

    try:
        with open(file_path, encoding="utf-8") as handle:
            raw_content = handle.read()
        frontmatter = parse_frontmatter(raw_content).frontmatter
        skill_dir = os.path.dirname(file_path)
        parent_dir_name = os.path.basename(skill_dir)

        # Validate description
        desc_errors = _validate_description(frontmatter.get("description"))
        for error in desc_errors:
            diagnostics.append({"type": "warning", "message": error, "path": file_path})

        # Use name from frontmatter, or fall back to parent directory name
        name = (
            frontmatter.get("name")
            if isinstance(frontmatter.get("name"), str)
            else None
        )
        name = name or parent_dir_name

        # Validate name
        name_errors = _validate_name(name)
        for error in name_errors:
            diagnostics.append({"type": "warning", "message": error, "path": file_path})

        # Still load the skill even with warnings (unless description is completely missing)
        description = frontmatter.get("description")
        if not isinstance(description, str) or description.strip() == "":
            return {"skill": None, "diagnostics": diagnostics}

        return {
            "skill": {
                "name": name,
                "description": description,
                "filePath": file_path,
                "baseDir": skill_dir,
                "sourceInfo": _create_skill_source_info(file_path, skill_dir, source),
                "disableModelInvocation": frontmatter.get("disable-model-invocation")
                is True,
            },
            "diagnostics": diagnostics,
        }
    except Exception as error:  # noqa: BLE001 - mirrors the source's broad catch
        message = str(error) if str(error) else "failed to parse skill file"
        diagnostics.append({"type": "warning", "message": message, "path": file_path})
        return {"skill": None, "diagnostics": diagnostics}


def format_skills_for_prompt(skills: list[Skill]) -> str:
    """Format skills for inclusion in a system prompt.

    Uses XML format per Agent Skills standard.
    See: https://agentskills.io/integrate-skills

    Skills with disableModelInvocation=True are excluded from the prompt
    (they can only be invoked explicitly via /skill:name commands).
    """
    visible_skills = [
        skill for skill in skills if not skill.get("disableModelInvocation")
    ]

    if not visible_skills:
        return ""

    lines = [
        "\n\nThe following skills provide specialized instructions for specific tasks.",
        "Use the read tool to load a skill's file when the task matches its description.",
        "When a skill file references a relative path, resolve it against the skill directory (parent of SKILL.md / dirname of the path) and use that absolute path in tool commands.",
        "",
        "<available_skills>",
    ]

    for skill in visible_skills:
        lines.append("  <skill>")
        lines.append(f"    <name>{_escape_xml(skill['name'])}</name>")
        lines.append(
            f"    <description>{_escape_xml(skill['description'])}</description>"
        )
        lines.append(f"    <location>{_escape_xml(skill['filePath'])}</location>")
        lines.append("  </skill>")

    lines.append("</available_skills>")

    return "\n".join(lines)


def _escape_xml(str: str) -> str:
    return (
        str.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def load_skills(options: LoadSkillsOptions) -> LoadSkillsResult:
    """Load skills from all configured locations.

    Returns skills and any validation diagnostics.
    """
    agent_dir = options.get("agentDir")
    skill_paths = options.get("skillPaths") or []
    include_defaults = bool(options.get("includeDefaults"))

    # Resolve agentDir - if not provided, use default from config
    resolved_cwd = resolve_path(options.get("cwd", ""))
    resolved_agent_dir = resolve_path(agent_dir or get_agent_dir())

    skill_map: dict[str, Skill] = {}
    real_path_set: set[str] = set()
    all_diagnostics: list[ResourceDiagnostic] = []
    collision_diagnostics: list[ResourceDiagnostic] = []

    def add_skills(result: LoadSkillsResult) -> None:
        all_diagnostics.extend(result["diagnostics"])
        for skill in result["skills"]:
            # 解析符号链接以检测重复文件
            file_path = skill.get("filePath")
            if file_path is None:
                continue
            real_path = canonicalize_path(file_path)

            # Skip silently if we've already loaded this exact file (via symlink)
            if real_path in real_path_set:
                continue

            existing = skill_map.get(skill["name"])
            if existing:
                collision_diagnostics.append(
                    {
                        "type": "collision",
                        "message": f'name "{skill["name"]}" collision',
                        "path": skill["filePath"],
                        "collision": {
                            "resourceType": "skill",
                            "name": skill["name"],
                            "winnerPath": existing["filePath"],
                            "loserPath": skill["filePath"],
                        },
                    }
                )
            else:
                skill_map[skill["name"]] = skill
                real_path_set.add(real_path)

    if include_defaults:
        add_skills(
            _load_skills_from_dir_internal(
                os.path.join(resolved_agent_dir, "skills"), "user", True
            )
        )
        add_skills(
            _load_skills_from_dir_internal(
                _resolve(resolved_cwd, CONFIG_DIR_NAME, "skills"), "project", True
            )
        )

    user_skills_dir = os.path.join(resolved_agent_dir, "skills")
    project_skills_dir = _resolve(resolved_cwd, CONFIG_DIR_NAME, "skills")

    def is_under_path(target: str, root: str) -> bool:
        normalized_root = _resolve(root)
        if target == normalized_root:
            return True
        prefix = (
            normalized_root
            if normalized_root.endswith(os.sep)
            else f"{normalized_root}{os.sep}"
        )
        return target.startswith(prefix)

    def get_source(resolved_path: str) -> str:
        if not include_defaults:
            if is_under_path(resolved_path, user_skills_dir):
                return "user"
            if is_under_path(resolved_path, project_skills_dir):
                return "project"
        return "path"

    for raw_path in skill_paths:
        resolved_path = resolve_path(raw_path, resolved_cwd, {"trim": True})
        if not os.path.exists(resolved_path):
            all_diagnostics.append(
                {
                    "type": "warning",
                    "message": "skill path does not exist",
                    "path": resolved_path,
                }
            )
            continue

        try:
            is_directory = os.path.isdir(resolved_path)
            is_file = os.path.isfile(resolved_path)
            source = get_source(resolved_path)
            if is_directory:
                add_skills(_load_skills_from_dir_internal(resolved_path, source, True))
            elif is_file and resolved_path.endswith(".md"):
                result = _load_skill_from_file(resolved_path, source)
                if result["skill"]:
                    add_skills(
                        {
                            "skills": [result["skill"]],
                            "diagnostics": result["diagnostics"],
                        }
                    )
                else:
                    all_diagnostics.extend(result["diagnostics"])
            else:
                all_diagnostics.append(
                    {
                        "type": "warning",
                        "message": "skill path is not a markdown file",
                        "path": resolved_path,
                    }
                )
        except Exception as error:  # noqa: BLE001 - mirrors the source's broad catch
            message = str(error) if str(error) else "failed to read skill path"
            all_diagnostics.append(
                {"type": "warning", "message": message, "path": resolved_path}
            )

    return {
        "skills": list(skill_map.values()),
        "diagnostics": [*all_diagnostics, *collision_diagnostics],
    }

"""skills 与 system prompt 构建。"""

import os
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any, Required, TypedDict
from xml.sax.saxutils import escape as _xml_escape

from agent.harness.messages import BRANCH_SUMMARY_PREFIX as BRANCH_SUMMARY_PREFIX
from agent.harness.messages import BRANCH_SUMMARY_SUFFIX as BRANCH_SUMMARY_SUFFIX
from agent.harness.messages import (
    COMPACTION_SUMMARY_PREFIX as COMPACTION_SUMMARY_PREFIX,
)
from agent.harness.messages import (
    COMPACTION_SUMMARY_SUFFIX as COMPACTION_SUMMARY_SUFFIX,
)
from agent.harness.messages import bash_execution_to_text as bash_execution_to_text
from agent.harness.messages import convert_to_llm as convert_to_llm
from agent.harness.messages import (
    create_branch_summary_message as create_branch_summary_message,
)
from agent.harness.messages import (
    create_compaction_summary_message as create_compaction_summary_message,
)
from agent.harness.messages import create_custom_message as create_custom_message
from agent.types import BashExecutionMessage as BashExecutionMessage
from agent.types import BranchSummaryMessage as BranchSummaryMessage
from agent.types import CompactionSummaryMessage as CompactionSummaryMessage
from agent.types import CustomMessage as CustomMessage
from coding_agent.app_config import (
    CONFIG_DIR_NAME,
    get_agent_dir,
    get_docs_path,
    get_examples_path,
    get_readme_path,
)
from coding_agent.utils.git import IgnoreMatcher
from coding_agent.utils.paths import canonicalize_path, resolve_path, to_posix_path
from coding_agent.utils.serialization import parse_frontmatter

from .runtime import ResourceDiagnostic
from .workspace import add_ignore_rules, create_synthetic_source_info

if TYPE_CHECKING:
    from coding_agent.core.workspace import SourceInfo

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


# 与手写转义保持一致：单双引号也编码，便于嵌入 XML 属性。
_XML_ENTITIES = {'"': "&quot;", "'": "&apos;"}


class LoadSkillsResult(TypedDict, total=False):
    skills: Required[list[Skill]]
    diagnostics: Required[list[ResourceDiagnostic]]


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
        lines.append(f"    <name>{_xml_escape(skill['name'], _XML_ENTITIES)}</name>")
        lines.append(
            f"    <description>{_xml_escape(skill['description'], _XML_ENTITIES)}</description>"
        )
        lines.append(
            f"    <location>{_xml_escape(skill['filePath'], _XML_ENTITIES)}</location>"
        )
        lines.append("  </skill>")

    lines.append("</available_skills>")

    return "\n".join(lines)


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


class ContextFile(TypedDict):
    path: str
    content: str


class BuildSystemPromptOptions(TypedDict, total=False):
    #: Custom system prompt (replaces default).
    customPrompt: str | None
    #: Tools to include in prompt. Default: [read, bash, edit, write]
    selectedTools: list[str]
    #: Optional one-line tool snippets keyed by tool name.
    toolSnippets: dict[str, str]
    #: Additional guideline bullets appended to the default system prompt guidelines.
    promptGuidelines: list[str]
    #: Text to append to system prompt.
    appendSystemPrompt: str | None
    #: Working directory.
    cwd: str
    #: Pre-loaded context files.
    contextFiles: list[ContextFile]
    #: Pre-loaded skills.
    skills: list[Skill]


def build_system_prompt(options: BuildSystemPromptOptions) -> str:
    """Build the system prompt with tools, guidelines, and context."""
    custom_prompt = options.get("customPrompt")
    selected_tools = options.get("selectedTools")
    tool_snippets = options.get("toolSnippets")
    prompt_guidelines = options.get("promptGuidelines")
    append_system_prompt = options.get("appendSystemPrompt")
    cwd = options.get("cwd", "")
    provided_context_files = options.get("contextFiles")
    provided_skills = options.get("skills")
    resolved_cwd = cwd
    prompt_cwd = resolved_cwd.replace("\\", "/")

    now = datetime.now()
    year = now.year
    month = str(now.month).rjust(2, "0")
    day = str(now.day).rjust(2, "0")
    date = f"{year}-{month}-{day}"

    append_section = f"\n\n{append_system_prompt}" if append_system_prompt else ""

    context_files = provided_context_files if provided_context_files is not None else []
    skills = provided_skills if provided_skills is not None else []

    if custom_prompt:
        prompt = custom_prompt

        if append_section:
            prompt += append_section

        # Append project context files
        if context_files:
            prompt += "\n\n<project_context>\n\n"
            prompt += "Project-specific instructions and guidelines:\n\n"
            for context_file in context_files:
                file_path = context_file["path"]
                content = context_file["content"]
                prompt += f'<project_instructions path="{file_path}">\n{content}\n</project_instructions>\n\n'
            prompt += "</project_context>\n"

        # Append skills section (only if read tool is available)
        custom_prompt_has_read = selected_tools is None or "read" in selected_tools
        if custom_prompt_has_read and skills:
            prompt += format_skills_for_prompt(skills)

        # Add date and working directory last
        prompt += f"\nCurrent date: {date}"
        prompt += f"\nCurrent working directory: {prompt_cwd}"

        return prompt

    # Get absolute paths to documentation and examples
    readme_path = get_readme_path()
    docs_path = get_docs_path()
    examples_path = get_examples_path()

    # 安装包不一定带仓库根目录的文档；只列出真实存在的路径，避免模型读空气。
    documentation_lines: list[str] = []
    if os.path.isfile(readme_path):
        documentation_lines.append(f"- Main documentation: {readme_path}")
    has_docs = os.path.isdir(docs_path)
    if has_docs:
        documentation_lines.append(f"- Additional docs: {docs_path}")
    has_examples = os.path.isdir(examples_path)
    if has_examples:
        documentation_lines.append(f"- Examples: {examples_path}")
    if documentation_lines:
        documentation = (
            "\nSeed documentation (read only when the user asks about seed "
            "itself, its SDK, extensions, themes, skills, or TUI):\n"
            + "\n".join(documentation_lines)
            + "\n- The paths above are absolute."
        )
        descriptions: list[str] = []
        if has_docs:
            descriptions.append(
                "The docs directory covers the architecture, session manager, "
                "TUI design, and desktop release process"
            )
        if has_examples:
            descriptions.append("runnable examples live under the examples directory")
        if descriptions:
            documentation += " " + "; ".join(descriptions) + "."
        documentation += (
            "\n- When working on seed topics, read the relevant files completely "
            "and follow their links before implementing."
        )
    else:
        documentation = (
            "\nSeed documentation is not bundled with this installation; "
            "do not look for local docs or examples."
        )

    # Build tools list based on selected tools.
    # A tool appears in Available tools only when the caller provides a one-line snippet.
    tools = (
        selected_tools
        if selected_tools is not None
        else ["read", "bash", "edit", "write"]
    )
    visible_tools = [name for name in tools if (tool_snippets or {}).get(name)]
    tools_list = (
        "\n".join(
            f"- {name}: {(tool_snippets or {}).get(name)}" for name in visible_tools
        )
        if visible_tools
        else "(none)"
    )

    # Build guidelines based on which tools are actually available
    guidelines_list: list[str] = []
    guidelines_set: set[str] = set()

    def add_guideline(guideline: str) -> None:
        if guideline in guidelines_set:
            return
        guidelines_set.add(guideline)
        guidelines_list.append(guideline)

    has_bash = "bash" in tools
    has_grep = "grep" in tools
    has_find = "find" in tools
    has_ls = "ls" in tools
    has_read = "read" in tools

    # File exploration guidelines
    if has_bash and not has_grep and not has_find and not has_ls:
        add_guideline("Use bash for file operations like ls, rg, find")

    for guideline in prompt_guidelines or []:
        normalized = guideline.strip()
        if len(normalized) > 0:
            add_guideline(normalized)

    # Always include these
    add_guideline("Be concise in your responses")
    add_guideline("Show file paths clearly when working with files")

    guidelines = "\n".join(f"- {guideline}" for guideline in guidelines_list)

    prompt = f"""You are an expert coding assistant operating inside seed, a coding agent harness. You help users by reading files, executing commands, editing code, and writing new files.

Available tools:
{tools_list}

In addition to the tools above, you may have access to other custom tools depending on the project.

Guidelines:
{guidelines}
{documentation}"""

    if append_section:
        prompt += append_section

    # Append project context files
    if context_files:
        prompt += "\n\n<project_context>\n\n"
        prompt += "Project-specific instructions and guidelines:\n\n"
        for context_file in context_files:
            file_path = context_file["path"]
            content = context_file["content"]
            prompt += f'<project_instructions path="{file_path}">\n{content}\n</project_instructions>\n\n'
        prompt += "</project_context>\n"

    # Append skills section (only if read tool is available)
    if has_read and skills:
        prompt += format_skills_for_prompt(skills)

    # Add date and working directory last
    prompt += f"\nCurrent date: {date}"
    prompt += f"\nCurrent working directory: {prompt_cwd}"

    return prompt

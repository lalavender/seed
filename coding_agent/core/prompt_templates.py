"""Coding-agent prompt template loading.

``node:fs`` is replaced by :mod:`os`; frontmatter parsing is shared with the
harness through ``agent.harness._frontmatter``.
"""

import os
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Required, TypedDict

from coding_agent.config import CONFIG_DIR_NAME
from coding_agent.core.source_info import create_synthetic_source_info
from coding_agent.utils.frontmatter import parse_frontmatter
from coding_agent.utils.paths import resolve_path

if TYPE_CHECKING:
    from coding_agent.core.source_info import SourceInfo

__all__ = [
    "LoadPromptTemplatesOptions",
    "PromptTemplate",
    "expand_prompt_template",
    "load_prompt_templates",
    "parse_command_args",
    "substitute_args",
]


class PromptTemplate(TypedDict, total=False):
    """Represents a prompt template loaded from a markdown file."""

    name: Required[str]
    description: str | None
    argumentHint: str
    content: Required[str]
    sourceInfo: SourceInfo
    filePath: str  # Absolute path to the template file


def _resolve(*parts: str) -> str:
    """``path.resolve(...parts)`` without following symlinks."""
    return os.path.abspath(os.path.join(*parts))


def parse_command_args(args_string: str) -> list[str]:
    """Parse command arguments respecting quoted strings (bash-style).

    Returns array of arguments.
    """
    args: list[str] = []
    current = ""
    in_quote: str | None = None

    for char in args_string:
        if in_quote:
            if char == in_quote:
                in_quote = None
            else:
                current += char
        elif char == '"' or char == "'":
            in_quote = char
        elif re.match(r"\s", char):
            if current:
                args.append(current)
                current = ""
        else:
            current += char

    if current:
        args.append(current)

    return args


def substitute_args(content: str, args: list[str]) -> str:
    """Substitute argument placeholders in template content.

    Supports:

    - ``$1``, ``$2``, ... for positional args
    - ``$@`` and ``$ARGUMENTS`` for all args
    - ``${N:-default}`` for positional arg N with default when missing/empty
    - ``${@:N}`` for args from Nth onwards (bash-style slicing)
    - ``${@:N:L}`` for L args starting from Nth

    Note: Replacement happens on the template string only. Argument and default
    values containing patterns like ``$1``, ``$@``, or ``$ARGUMENTS`` are NOT
    recursively substituted.
    """
    all_args = " ".join(args)

    def _replace(match: re.Match[str]) -> str:
        default_num, default_value, slice_start, slice_length, simple = match.groups()

        if default_num:
            index = int(default_num, 10) - 1
            value = args[index] if index < len(args) else ""
            return value if value else default_value

        if slice_start:
            start = (
                int(slice_start, 10) - 1
            )  # Convert to 0-indexed (user provides 1-indexed)
            # Treat 0 as 1 (bash convention: args start at 1)
            start = max(start, 0)

            if slice_length:
                length = int(slice_length, 10)
                return " ".join(args[start : start + length])
            return " ".join(args[start:])

        if simple == "ARGUMENTS" or simple == "@":
            return all_args

        index = int(simple, 10) - 1
        return args[index] if index < len(args) else ""

    return re.sub(
        r"\$\{(\d+):-([^}]*)\}|\$\{@:(\d+)(?::(\d+))?\}|\$(ARGUMENTS|@|\d+)",
        _replace,
        content,
    )


def _load_template_from_file(
    file_path: str, source_info: SourceInfo
) -> PromptTemplate | None:
    try:
        with open(file_path, encoding="utf-8") as handle:
            raw_content = handle.read()
        parsed = parse_frontmatter(raw_content)
        frontmatter = parsed.frontmatter
        body = parsed.body

        name = re.sub(r"\.md$", "", os.path.basename(file_path))

        # Get description from frontmatter or first non-empty line
        description = (
            frontmatter.get("description")
            if isinstance(frontmatter.get("description"), str)
            else ""
        )
        if not description:
            first_line = next((line for line in body.split("\n") if line.strip()), None)
            if first_line:
                # Truncate if too long
                description = first_line[:60]
                if len(first_line) > 60:
                    description += "..."

        template: PromptTemplate = {
            "name": name,
            "description": description,
            "content": body,
            "sourceInfo": source_info,
            "filePath": file_path,
        }
        if frontmatter.get("argument-hint"):
            template["argumentHint"] = frontmatter["argument-hint"]
        return template
    except Exception:  # noqa: BLE001 - mirrors the source's broad catch
        return None


def _load_templates_from_dir(
    dir: str, get_source_info: Callable[[str], SourceInfo]
) -> list[PromptTemplate]:
    """Scan a directory for .md files (non-recursive) and load them as prompt templates."""
    templates: list[PromptTemplate] = []

    if not os.path.exists(dir):
        return templates

    try:
        entries = list(os.scandir(dir))

        for entry in entries:
            full_path = os.path.join(dir, entry.name)

            # For symlinks, check whether they point to a file
            is_file = entry.is_file(follow_symlinks=False)
            if entry.is_symlink():
                try:
                    os.stat(full_path)
                except OSError:
                    # Broken symlink, skip it
                    continue
                is_file = os.path.isfile(full_path)

            if is_file and entry.name.endswith(".md"):
                template = _load_template_from_file(
                    full_path, get_source_info(full_path)
                )
                if template:
                    templates.append(template)
    except OSError:
        return templates

    return templates


class LoadPromptTemplatesOptions(TypedDict, total=False):
    #: Working directory for project-local templates.
    cwd: str
    #: Agent config directory for global templates.
    agentDir: str
    #: Explicit prompt template paths (files or directories).
    promptPaths: list[str]
    #: Include default prompt directories.
    includeDefaults: bool


def load_prompt_templates(options: LoadPromptTemplatesOptions) -> list[PromptTemplate]:
    """Load all prompt templates from:

    1. Global: agentDir/prompts/
    2. Project: cwd/{CONFIG_DIR_NAME}/prompts/
    3. Explicit prompt paths
    """
    resolved_cwd = resolve_path(options.get("cwd", ""))
    resolved_agent_dir = resolve_path(options.get("agentDir", ""))
    prompt_paths = options.get("promptPaths") or []
    include_defaults = bool(options.get("includeDefaults"))

    templates: list[PromptTemplate] = []

    global_prompts_dir = os.path.join(resolved_agent_dir, "prompts")
    project_prompts_dir = _resolve(resolved_cwd, CONFIG_DIR_NAME, "prompts")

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

    def get_source_info(resolved_path: str) -> SourceInfo:
        if is_under_path(resolved_path, global_prompts_dir):
            return create_synthetic_source_info(
                resolved_path,
                {
                    "source": "local",
                    "scope": "user",
                    "baseDir": global_prompts_dir,
                },
            )
        if is_under_path(resolved_path, project_prompts_dir):
            return create_synthetic_source_info(
                resolved_path,
                {
                    "source": "local",
                    "scope": "project",
                    "baseDir": project_prompts_dir,
                },
            )
        return create_synthetic_source_info(
            resolved_path,
            {
                "source": "local",
                "baseDir": resolved_path
                if os.path.isdir(resolved_path)
                else os.path.dirname(resolved_path),
            },
        )

    if include_defaults:
        templates.extend(_load_templates_from_dir(global_prompts_dir, get_source_info))
        templates.extend(_load_templates_from_dir(project_prompts_dir, get_source_info))

    # 3. Load explicit prompt paths
    for raw_path in prompt_paths:
        resolved_path = resolve_path(raw_path, resolved_cwd, {"trim": True})
        if not os.path.exists(resolved_path):
            continue

        try:
            is_directory = os.path.isdir(resolved_path)
            if is_directory:
                templates.extend(
                    _load_templates_from_dir(resolved_path, get_source_info)
                )
            elif os.path.isfile(resolved_path) and resolved_path.endswith(".md"):
                template = _load_template_from_file(
                    resolved_path, get_source_info(resolved_path)
                )
                if template:
                    templates.append(template)
        except OSError:
            # Ignore read failures
            pass

    return templates


def expand_prompt_template(text: str, templates: list[PromptTemplate]) -> str:
    """Expand a prompt template if it matches a template name.

    Returns the expanded content or the original text if not a template.
    """
    if not text.startswith("/"):
        return text

    match = re.match(r"^/([^\s]+)(?:\s+([\s\S]*))?$", text)
    if not match:
        return text

    template_name = match.group(1)
    args_string = match.group(2) or ""

    template = next((t for t in templates if t["name"] == template_name), None)
    if template:
        args = parse_command_args(args_string)
        return substitute_args(template["content"], args)

    return text

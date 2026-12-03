"""构建默认系统提示词。"""

from datetime import datetime
from typing import TypedDict

from coding_agent.config import get_docs_path, get_examples_path, get_readme_path
from coding_agent.core.skills import Skill, format_skills_for_prompt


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

Seed documentation (read only when the user asks about seed itself, its SDK, extensions, themes, skills, or TUI):
- Main documentation: {readme_path}
- Additional docs: {docs_path}
- Examples: {examples_path} (extensions, custom tools, SDK)
- When reading seed docs or examples, resolve docs/... under Additional docs and examples/... under Examples, not the current working directory
- When asked about: extensions (docs/extensions.md, examples/extensions/), themes (docs/themes.md), skills (docs/skills.md), prompt templates (docs/prompt-templates.md), TUI components (docs/tui.md), keybindings (docs/keybindings.md), SDK integrations (docs/sdk.md), custom providers (docs/custom-provider.md), adding models (docs/models.md), seed packages (docs/packages.md)
- When working on seed topics, read the docs and examples, and follow .md cross-references before implementing
- Always read seed .md files completely and follow links to related docs (e.g., tui.md for TUI API details)"""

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

"""加载与格式化 prompt template。"""

import re
from collections.abc import Callable
from typing import Any

from .file_kind import ResourceDiagnostic, resolve_file_kind
from .frontmatter import parse_frontmatter
from .types import ExecutionEnv, PromptTemplate
from .utils.env_path import basename_env_path

PromptTemplateDiagnostic = ResourceDiagnostic


async def load_prompt_templates(
    env: ExecutionEnv,
    paths: str | list[str],
) -> dict[str, list]:
    """从一或多个路径加载 prompt template。

    目录输入会以非递归方式加载其直接的 ``.md`` 子文件。文件输入会加载显式指
    定的 ``.md`` 文件。缺失的路径与非 markdown 文件会被跳过。读取和解析失败
    会作为诊断信息返回。
    """
    prompt_templates: list[Any] = []
    diagnostics: list[PromptTemplateDiagnostic] = []
    for path in paths if isinstance(paths, list) else [paths]:
        info_result = await env.file_info(path)
        if info_result["ok"] is not True:
            if info_result["error"].code != "not_found":
                diagnostics.append(
                    {
                        "type": "warning",
                        "code": "file_info_failed",
                        "message": str(info_result["error"]),
                        "path": path,
                    }
                )
            continue
        info = info_result["value"]
        kind = await resolve_file_kind(env, info, diagnostics)
        if kind == "directory":
            result = await load_templates_from_dir(env, info["path"])
            prompt_templates.extend(result["promptTemplates"])
            diagnostics.extend(result["diagnostics"])
        elif kind == "file" and info["name"].endswith(".md"):
            result = await load_template_from_file(env, info["path"])
            if result["promptTemplate"]:
                prompt_templates.append(result["promptTemplate"])
            diagnostics.extend(result["diagnostics"])
    return {"promptTemplates": prompt_templates, "diagnostics": diagnostics}


async def load_sourced_prompt_templates(
    env: ExecutionEnv,
    inputs: list[dict[str, Any]],
    map_prompt_template: Callable[[Any, Any], Any] | None = None,
) -> dict[str, list]:
    """从带来源标记的路径加载 prompt template。"""
    prompt_templates: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    for item in inputs:
        result = await load_prompt_templates(env, item["path"])
        for prompt_template in result["promptTemplates"]:
            prompt_templates.append(
                {
                    "promptTemplate": map_prompt_template(
                        prompt_template, item["source"]
                    )
                    if map_prompt_template
                    else prompt_template,
                    "source": item["source"],
                }
            )
        for diagnostic in result["diagnostics"]:
            diagnostics.append({**diagnostic, "source": item["source"]})
    return {"promptTemplates": prompt_templates, "diagnostics": diagnostics}


async def load_templates_from_dir(
    env: ExecutionEnv,
    directory: str,
) -> dict[str, list]:
    """加载目录中的直接 .md 模板。"""
    prompt_templates: list[Any] = []
    diagnostics: list[PromptTemplateDiagnostic] = []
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
        return {"promptTemplates": prompt_templates, "diagnostics": diagnostics}
    entries = entries_result["value"]

    for entry in sorted(entries, key=lambda item: item["name"]):
        kind = await resolve_file_kind(env, entry, diagnostics)
        if kind != "file" or not entry["name"].endswith(".md"):
            continue
        result = await load_template_from_file(env, entry["path"])
        if result["promptTemplate"]:
            prompt_templates.append(result["promptTemplate"])
        diagnostics.extend(result["diagnostics"])
    return {"promptTemplates": prompt_templates, "diagnostics": diagnostics}


async def load_template_from_file(
    env: ExecutionEnv,
    file_path: str,
) -> dict[str, Any]:
    """读取单个 .md 模板。"""
    diagnostics: list[PromptTemplateDiagnostic] = []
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
        return {"promptTemplate": None, "diagnostics": diagnostics}

    parsed = parse_frontmatter(raw_content["value"])
    frontmatter = parsed.frontmatter
    body = parsed.body
    first_line = next((line for line in body.split("\n") if line.strip()), None)
    description = (
        frontmatter.get("description")
        if isinstance(frontmatter.get("description"), str)
        else ""
    )
    if not description and first_line:
        description = first_line[:60]
        if len(first_line) > 60:
            description += "..."
    return {
        "promptTemplate": {
            "name": re.sub(
                r"\.md$", "", basename_env_path(file_path), flags=re.IGNORECASE
            ),
            "description": description,
            "content": body,
        },
        "diagnostics": diagnostics,
    }


def parse_command_args(args_string: str) -> list[str]:
    """使用简单的 shell 风格单引号/双引号解析参数字符串。"""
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
        elif char == " " or char == "\t":
            if current:
                args.append(current)
                current = ""
        else:
            current += char
    if current:
        args.append(current)
    return args


def substitute_args(content: str, args: list[str]) -> str:
    """替换占位符（``$1``、``$@``、``$ARGUMENTS``、``${@:N}``、``${@:N:L}``）。"""
    result = content

    def _replace_index(match: re.Match[str]) -> str:
        index = int(match.group(1))
        return args[index - 1] if index - 1 < len(args) else ""

    result = re.sub(r"\$(\d+)", _replace_index, result)

    def _replace_slice(match: re.Match[str]) -> str:
        start = int(match.group(1)) - 1
        start = max(start, 0)
        if match.group(2):
            return " ".join(args[start : start + int(match.group(2))])
        return " ".join(args[start:])

    result = re.sub(r"\$\{@:(\d+)(?::(\d+))?\}", _replace_slice, result)
    all_args = " ".join(args)
    result = result.replace("$ARGUMENTS", all_args)
    return result.replace("$@", all_args)


def format_prompt_template_invocation(
    template: PromptTemplate, args: list[str] | None = None
) -> str:
    """按位置参数格式化 prompt template 的调用。"""
    return substitute_args(template["content"], args or [])

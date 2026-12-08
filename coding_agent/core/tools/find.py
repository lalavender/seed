"""Glob file search via fd.

Deviation: the fd child process is an :mod:`asyncio` subprocess whose stdout is
read line by line; ``node:readline`` has no direct twin.
"""

import asyncio
import builtins
import os
import re
from contextlib import suppress
from typing import TYPE_CHECKING, Any, TypedDict, cast

from ui.tui import Text

from ...utils.paths import to_posix_path
from ...utils.tools_manager import ensure_tool
from .async_abort import await_maybe, check_aborted
from .render_utils import (
    coerce_str,
    get_field,
    get_text_output,
    invalid_arg_text,
    shorten_path,
)
from .support.text_output import read_stream_text
from .support.tool_definition_wrapper import wrap_tool_definition
from .support.tool_paths import resolve_to_cwd
from .support.truncate import DEFAULT_MAX_BYTES, format_size, truncate_head
from .tool_types import FindToolDetails
from .tool_types import FindToolInput as FindToolInput

if TYPE_CHECKING:
    from coding_agent.core.tools.tool_types import (
        ToolDefinition,
        ToolRenderContext,
        ToolRenderResultOptions,
    )
    from coding_agent.theme import Theme

FIND_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "pattern": {
            "type": "string",
            "description": "Glob pattern to match files, e.g. '*.ts', '**/*.json', or 'src/**/*.spec.ts'",
        },
        "path": {
            "type": "string",
            "description": "Directory to search in (default: current directory)",
        },
        "limit": {
            "type": "number",
            "description": "Maximum number of results (default: 1000)",
        },
    },
    "required": ["pattern"],
}

DEFAULT_LIMIT = 1000


class FindOperations(TypedDict, total=False):
    """Pluggable operations for the find tool (override for remote systems)."""

    exists: Any
    glob: Any


DEFAULT_FIND_OPERATIONS: FindOperations = {
    "exists": os.path.exists,
    # This is a placeholder. Actual fd execution happens in execute() when no custom glob is provided.
    "glob": lambda pattern, cwd, options: [],
}


class FindToolOptions(TypedDict, total=False):
    operations: FindOperations


def format_find_call(args: Any, theme: Theme) -> str:
    pattern = coerce_str(get_field(args, "pattern"))
    raw_path = coerce_str(get_field(args, "path"))
    path = shorten_path(raw_path or ".") if raw_path is not None else None
    limit = get_field(args, "limit")
    invalid_arg = invalid_arg_text(theme)
    text = (
        theme.fg("toolTitle", theme.bold("find"))
        + " "
        + (invalid_arg if pattern is None else theme.fg("accent", pattern or ""))
        + theme.fg("toolOutput", f" in {invalid_arg if path is None else path}")
    )
    if limit is not None:
        text += theme.fg("toolOutput", f" (limit {limit})")
    return text


def format_find_result(
    result: dict[str, Any],
    options: ToolRenderResultOptions,
    theme: Theme,
    show_images: bool,
) -> str:
    from coding_agent.keybinding_hints import (
        expand_hint,  # 延迟导入：提示文案只在渲染时拼接，避免核心层导入期加载键绑定
    )

    output = get_text_output(result, show_images).strip()
    text = ""
    if output:
        lines = output.split("\n")
        max_lines = len(lines) if get_field(options, "expanded") else 20
        display_lines = lines[:max_lines]
        remaining = len(lines) - max_lines
        text += "\n" + "\n".join(theme.fg("toolOutput", line) for line in display_lines)
        if remaining > 0:
            text += (
                theme.fg("muted", f"\n... ({remaining} more lines,")
                + " "
                + expand_hint("to expand")
                + theme.fg("muted", ")")
            )

    details = get_field(result, "details") or {}
    result_limit = details.get("resultLimitReached")
    truncation = details.get("truncation")
    if result_limit or (truncation and truncation.get("truncated")):
        warnings: list[str] = []
        if result_limit:
            warnings.append(f"{result_limit} results limit")
        if truncation and truncation.get("truncated"):
            warnings.append(
                f"{format_size(truncation.get('maxBytes') or DEFAULT_MAX_BYTES)} limit"
            )
        text += "\n" + theme.fg("warning", f"[Truncated: {', '.join(warnings)}]")
    return text


def _build_find_output(
    relativized: list[str], result_limit_reached: bool, effective_limit: int
) -> dict[str, Any]:
    raw_output = "\n".join(relativized)
    truncation = truncate_head(raw_output, {"maxLines": 2**53 - 1})
    result_output = truncation.get("content") or ""
    details: FindToolDetails = {}
    notices: list[str] = []
    if result_limit_reached:
        notices.append(
            f"{effective_limit} results limit reached. Use limit={effective_limit * 2} for more, or refine pattern"
        )
        details["resultLimitReached"] = effective_limit
    if truncation.get("truncated"):
        notices.append(f"{format_size(DEFAULT_MAX_BYTES)} limit reached")
        details["truncation"] = truncation
    if notices:
        result_output += f"\n\n[{'. '.join(notices)}]"
    return {
        "content": [{"type": "text", "text": result_output}],
        "details": details if details else None,
    }


class FdPattern(TypedDict):
    pattern: str
    fullPath: bool
    ignoreCase: bool


def prepare_fd_pattern(pattern: str, search_path: str) -> FdPattern:
    """把用户模式转成 fd 的调用参数。

    Path patterns are relative to the search directory, matching grep's glob:
    ``src/*.ts`` finds ``src/a.ts`` but not ``pkg/src/a.ts``. Patterns without
    ``/`` match file names at any depth. fd matches absolute paths in
    ``--full-path`` mode, so a relative path pattern is prefixed with the
    glob-escaped search root.
    """
    effective = pattern.replace("\\", "/") if os.name == "nt" else pattern
    effective = re.sub(r"^(?:\./)+", "", effective)
    is_path_pattern = "/" in effective
    is_relative_path_pattern = is_path_pattern and not os.path.isabs(effective)
    ignore_case = effective == effective.lower()
    if is_relative_path_pattern:
        root = search_path.rstrip("/\\")
        if os.name == "nt":
            root = root.replace("\\", "/")
        root = re.sub(r"([\\*?\[\]{}])", r"\\\1", root)
        effective = f"{root}/{effective}"
    return FdPattern(
        pattern=effective,
        fullPath=is_path_pattern,
        ignoreCase=ignore_case and is_relative_path_pattern,
    )


def create_find_tool_definition(
    cwd: str, options: FindToolOptions | None = None
) -> ToolDefinition:
    options = options or {}
    custom_ops = options.get("operations")

    async def execute(
        _tool_call_id: str,
        params: dict[str, Any],
        signal: Any = None,
        _on_update: Any = None,
        _ctx: Any = None,
    ) -> dict[str, Any]:
        check_aborted(signal)
        pattern = params["pattern"]
        search_dir = params.get("path")
        limit = params.get("limit")
        search_path = resolve_to_cwd(search_dir or ".", cwd)
        effective_limit = limit if limit is not None else DEFAULT_LIMIT
        ops = custom_ops or DEFAULT_FIND_OPERATIONS

        # If custom operations provide glob(), use that instead of fd.
        if custom_ops and custom_ops.get("glob"):
            if not await await_maybe(ops["exists"](search_path)):
                raise RuntimeError(f"Path not found: {search_path}")
            check_aborted(signal)
            results = await await_maybe(
                ops["glob"](
                    pattern,
                    search_path,
                    {
                        "ignore": ["**/node_modules/**", "**/.git/**"],
                        "limit": effective_limit,
                    },
                )
            )
            check_aborted(signal)
            if len(results) == 0:
                return {
                    "content": [
                        {"type": "text", "text": "No files found matching pattern"}
                    ],
                    "details": None,
                }

            # Relativize paths against the search root for stable output.
            relativized = [
                to_posix_path(p[len(search_path) + 1 :])
                if p.startswith(search_path)
                else to_posix_path(os.path.relpath(p, search_path))
                for p in results
            ]
            result_limit_reached = len(relativized) >= effective_limit
            return _build_find_output(
                relativized, result_limit_reached, effective_limit
            )

        # Default implementation uses fd.
        fd_path = await ensure_tool("fd", True)
        check_aborted(signal)
        if not fd_path:
            raise RuntimeError("fd is not available and could not be downloaded")

        args: list[str] = ["--glob", "--color=never", "--hidden"]

        # fd normally ignores .gitignore outside git repos, so keep --no-require-git
        # there. Inside repos, use fd's default git-aware behavior so parent
        # .gitignore rules stop at nested repo boundaries.
        inside_git_repo = False
        current = search_path
        while True:
            if os.path.exists(os.path.join(current, ".git")):
                inside_git_repo = True
                break
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
        if not inside_git_repo:
            args.append("--no-require-git")
        args.extend(["--max-results", builtins.str(effective_limit)])

        prepared_pattern = prepare_fd_pattern(pattern, search_path)
        if prepared_pattern["fullPath"]:
            args.append("--full-path")
        if prepared_pattern["ignoreCase"]:
            args.append("--ignore-case")
        args.extend(["--", prepared_pattern["pattern"], search_path])

        proc = await asyncio.create_subprocess_exec(
            fd_path,
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout = cast("asyncio.StreamReader", proc.stdout)
        stderr_task = asyncio.create_task(read_stream_text(proc.stderr))
        lines: list[str] = []

        def stop_child() -> None:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()

        try:
            while True:
                raw = await stdout.readline()
                if not raw:
                    break
                lines.append(raw.decode("utf-8", "replace").rstrip("\n"))
                if signal is not None and getattr(signal, "aborted", False):
                    stop_child()
                    break
            code = await proc.wait()
            stderr = await stderr_task
        except BaseException:
            stop_child()
            raise

        check_aborted(signal)
        output = "\n".join(lines)
        if code != 0:
            error_msg = stderr.strip() or f"fd exited with code {code}"
            if not output:
                raise RuntimeError(error_msg)
        if not output:
            return {
                "content": [
                    {"type": "text", "text": "No files found matching pattern"}
                ],
                "details": None,
            }

        relativized: list[str] = []
        for raw_line in lines:
            line = raw_line.rstrip("\r").strip()
            if not line:
                continue
            had_trailing_slash = line.endswith(("/", "\\"))
            relative_path = (
                line[len(search_path) + 1 :]
                if line.startswith(search_path)
                else os.path.relpath(line, search_path)
            )
            if had_trailing_slash and not relative_path.endswith("/"):
                relative_path += "/"
            relativized.append(to_posix_path(relative_path))

        result_limit_reached = len(relativized) >= effective_limit
        return _build_find_output(relativized, result_limit_reached, effective_limit)

    def render_call(args: Any, theme: Theme, context: ToolRenderContext) -> Text:
        text = get_field(context, "lastComponent")
        if text is None:
            text = Text("", 0, 0)
        text.set_text(format_find_call(args, theme))
        return text

    def render_result(
        result: dict[str, Any],
        options: ToolRenderResultOptions,
        theme: Theme,
        context: ToolRenderContext,
    ) -> Text:
        text = get_field(context, "lastComponent")
        if text is None:
            text = Text("", 0, 0)
        text.set_text(
            format_find_result(
                result, options, theme, get_field(context, "show_images")
            )
        )
        return text

    return {
        "name": "find",
        "label": "find",
        "description": (
            "Search for files by glob pattern. Returns matching file paths relative to the search directory. "
            f"Respects .gitignore. Output is truncated to {DEFAULT_LIMIT} results or "
            f"{DEFAULT_MAX_BYTES // 1024}KB (whichever is hit first)."
        ),
        "promptSnippet": "Find files by glob pattern (respects .gitignore)",
        "parameters": FIND_SCHEMA,
        "execute": execute,
        "renderCall": render_call,
        "renderResult": render_result,
    }


def create_find_tool(cwd: str, options: FindToolOptions | None = None) -> Any:
    return wrap_tool_definition(create_find_tool_definition(cwd, options))

"""Content search via ripgrep.

Deviation: the ripgrep child process is an :mod:`asyncio` subprocess whose stdout
is read line by line; ``node:readline`` has no direct twin.
"""

import asyncio
import json
import os
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict, cast

from ui.tui import Text

from ...utils.tools_manager import ensure_tool
from .path_utils import resolve_to_cwd
from .render_utils import (
    coerce_str,
    get_field,
    get_text_output,
    invalid_arg_text,
    shorten_path,
)
from .tool_definition_wrapper import wrap_tool_definition
from .tool_utils import await_maybe, check_aborted
from .truncate import (
    DEFAULT_MAX_BYTES,
    GREP_MAX_LINE_LENGTH,
    TruncationResult,
    format_size,
    truncate_head,
    truncate_line,
)

if TYPE_CHECKING:
    from coding_agent.core.extensions.types import (
        ToolDefinition,
        ToolRenderContext,
        ToolRenderResultOptions,
    )
    from coding_agent.modes.interactive.theme.theme import Theme

GREP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "pattern": {
            "type": "string",
            "description": "Search pattern (regex or literal string)",
        },
        "path": {
            "type": "string",
            "description": "Directory or file to search (default: current directory)",
        },
        "glob": {
            "type": "string",
            "description": "Filter files by glob pattern, e.g. '*.ts' or '**/*.spec.ts'",
        },
        "ignore_case": {
            "type": "boolean",
            "description": "Case-insensitive search (default: false)",
        },
        "literal": {
            "type": "boolean",
            "description": "Treat pattern as literal string instead of regex (default: false)",
        },
        "context": {
            "type": "number",
            "description": "Number of lines to show before and after each match (default: 0)",
        },
        "limit": {
            "type": "number",
            "description": "Maximum number of matches to return (default: 100)",
        },
    },
    "required": ["pattern"],
}

DEFAULT_LIMIT = 100


class GrepToolInput(TypedDict, total=False):
    pattern: str
    path: str
    glob: str
    ignore_case: bool
    literal: bool
    context: int
    limit: int


class GrepToolDetails(TypedDict, total=False):
    truncation: TruncationResult
    matchLimitReached: int
    linesTruncated: bool


class GrepOperations(TypedDict, total=False):
    """Pluggable operations for the grep tool (override for remote systems)."""

    isDirectory: Any
    readFile: Any


async def _default_is_directory(absolute_path: str) -> bool:
    return os.path.isdir(absolute_path)


async def _default_read_file(absolute_path: str) -> str:
    return await asyncio.to_thread(
        Path(absolute_path).read_text, encoding="utf-8", errors="replace"
    )


DEFAULT_GREP_OPERATIONS: GrepOperations = {
    "isDirectory": _default_is_directory,
    "readFile": _default_read_file,
}


class GrepToolOptions(TypedDict, total=False):
    operations: GrepOperations


def format_grep_call(args: Any, theme: Theme) -> str:
    pattern = coerce_str(get_field(args, "pattern"))
    raw_path = coerce_str(get_field(args, "path"))
    path = shorten_path(raw_path or ".") if raw_path is not None else None
    glob = coerce_str(get_field(args, "glob"))
    limit = get_field(args, "limit")
    invalid_arg = invalid_arg_text(theme)
    text = (
        theme.fg("toolTitle", theme.bold("grep"))
        + " "
        + (invalid_arg if pattern is None else theme.fg("accent", f"/{pattern or ''}/"))
        + theme.fg("toolOutput", f" in {invalid_arg if path is None else path}")
    )
    if glob:
        text += theme.fg("toolOutput", f" ({glob})")
    if limit is not None:
        text += theme.fg("toolOutput", f" limit {limit}")
    return text


def format_grep_result(
    result: dict[str, Any],
    options: ToolRenderResultOptions,
    theme: Theme,
    show_images: bool,
) -> str:
    from coding_agent.modes.interactive.components.keybinding_hints import expand_hint

    output = get_text_output(result, show_images).strip()
    text = ""
    if output:
        lines = output.split("\n")
        max_lines = len(lines) if get_field(options, "expanded") else 15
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
    match_limit = details.get("matchLimitReached")
    truncation = details.get("truncation")
    lines_truncated = details.get("linesTruncated")
    if match_limit or (truncation and truncation.get("truncated")) or lines_truncated:
        warnings: list[str] = []
        if match_limit:
            warnings.append(f"{match_limit} matches limit")
        if truncation and truncation.get("truncated"):
            warnings.append(
                f"{format_size(truncation.get('maxBytes') or DEFAULT_MAX_BYTES)} limit"
            )
        if lines_truncated:
            warnings.append("some lines truncated")
        text += "\n" + theme.fg("warning", f"[Truncated: {', '.join(warnings)}]")
    return text


async def _read_stream(stream: Any) -> str:
    chunks: list[bytes] = []
    while True:
        chunk = await stream.read(64 * 1024)
        if not chunk:
            return b"".join(chunks).decode("utf-8", "replace")
        chunks.append(chunk)


def create_grep_tool_definition(
    cwd: str, options: GrepToolOptions | None = None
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
        rg_path = await ensure_tool("rg", True)
        if not rg_path:
            raise RuntimeError(
                "ripgrep (rg) is not available and could not be downloaded"
            )

        pattern = params["pattern"]
        search_dir = params.get("path")
        glob = params.get("glob")
        ignore_case = params.get("ignore_case")
        literal = params.get("literal")
        context = params.get("context")
        limit = params.get("limit")
        search_path = resolve_to_cwd(search_dir or ".", cwd)
        ops = custom_ops or DEFAULT_GREP_OPERATIONS
        try:
            is_directory = await await_maybe(ops["isDirectory"](search_path))
        except OSError as error:
            raise RuntimeError(f"Path not found: {search_path}") from error

        context_value = context if context and context > 0 else 0
        effective_limit = max(1, limit if limit is not None else DEFAULT_LIMIT)

        def format_path(file_path: str) -> str:
            if is_directory:
                relative = os.path.relpath(file_path, search_path)
                if relative and not relative.startswith(".."):
                    return relative.replace("\\", "/")
            return os.path.basename(file_path)

        file_cache: dict[str, list[str]] = {}

        async def get_file_lines(file_path: str) -> list[str]:
            lines = file_cache.get(file_path)
            if lines is None:
                try:
                    content = await await_maybe(ops["readFile"](file_path))
                    lines = (
                        content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
                    )
                except OSError:
                    lines = []
                file_cache[file_path] = lines
            return lines

        args: list[str] = ["--json", "--line-number", "--color=never", "--hidden"]
        if ignore_case:
            args.append("--ignore-case")
        if literal:
            args.append("--fixed-strings")
        if glob:
            args.extend(["--glob", glob])
        args.extend(["--", pattern, search_path])

        proc = await asyncio.create_subprocess_exec(
            rg_path,
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout = cast("asyncio.StreamReader", proc.stdout)
        stderr_task = asyncio.create_task(_read_stream(proc.stderr))
        match_count = 0
        match_limit_reached = False
        lines_truncated = False
        killed_due_to_limit = False
        aborted = False
        matches: list[dict[str, Any]] = []

        def stop_child(due_to_limit: bool = False) -> None:
            nonlocal killed_due_to_limit
            if proc.returncode is None:
                killed_due_to_limit = due_to_limit
                with suppress(ProcessLookupError):
                    proc.kill()

        try:
            while True:
                raw = await stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").rstrip("\n")
                if not line.strip() or match_count >= effective_limit:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("type") == "match":
                    match_count += 1
                    data = event.get("data") or {}
                    file_path = (data.get("path") or {}).get("text")
                    line_number = data.get("line_number")
                    line_text = (data.get("lines") or {}).get("text")
                    if file_path and isinstance(line_number, (int, float)):
                        matches.append(
                            {
                                "filePath": file_path,
                                "line_number": int(line_number),
                                "line_text": line_text,
                            }
                        )
                    if match_count >= effective_limit:
                        match_limit_reached = True
                        stop_child(True)
                if signal is not None and getattr(signal, "aborted", False):
                    aborted = True
                    stop_child()
                    break
            code = await proc.wait()
            stderr = await stderr_task
        except BaseException:
            stop_child()
            raise

        if aborted or (signal is not None and getattr(signal, "aborted", False)):
            raise RuntimeError("Operation aborted")
        if not killed_due_to_limit and code != 0 and code != 1:
            error_msg = stderr.strip() or f"ripgrep exited with code {code}"
            raise RuntimeError(error_msg)
        if match_count == 0:
            return {
                "content": [{"type": "text", "text": "No matches found"}],
                "details": None,
            }

        output_lines: list[str] = []

        async def format_block(file_path: str, line_number: int) -> list[str]:
            nonlocal lines_truncated
            relative_path = format_path(file_path)
            lines = await get_file_lines(file_path)
            if not lines:
                return [f"{relative_path}:{line_number}: (unable to read file)"]
            block: list[str] = []
            start = (
                max(1, line_number - context_value)
                if context_value > 0
                else line_number
            )
            end = (
                min(len(lines), line_number + context_value)
                if context_value > 0
                else line_number
            )
            for current in range(start, end + 1):
                line_text = lines[current - 1] if current - 1 < len(lines) else ""
                sanitized = line_text.replace("\r", "")
                # Truncate long lines so grep output stays compact.
                truncation = truncate_line(sanitized)
                if truncation["wasTruncated"]:
                    lines_truncated = True
                if current == line_number:
                    block.append(f"{relative_path}:{current}: {truncation['text']}")
                else:
                    block.append(f"{relative_path}-{current}- {truncation['text']}")
            return block

        # Format matches after streaming finishes so custom readFile() backends can be async.
        for match in matches:
            if context_value == 0 and match.get("line_text") is not None:
                relative_path = format_path(match["filePath"])
                sanitized = match["line_text"].replace("\r\n", "\n").replace("\r", "")
                sanitized = sanitized.removesuffix("\n")
                truncation = truncate_line(sanitized)
                if truncation["wasTruncated"]:
                    lines_truncated = True
                output_lines.append(
                    f"{relative_path}:{match['line_number']}: {truncation['text']}"
                )
            else:
                output_lines.extend(
                    await format_block(match["filePath"], match["line_number"])
                )

        raw_output = "\n".join(output_lines)
        # Apply byte truncation. There is no line limit here because the match limit already capped rows.
        truncation = truncate_head(raw_output, {"maxLines": 2**53 - 1})
        output = truncation["content"]
        details: GrepToolDetails = {}
        # Build actionable notices for truncation and match limits.
        notices: list[str] = []
        if match_limit_reached:
            notices.append(
                f"{effective_limit} matches limit reached. Use limit={effective_limit * 2} for more, or refine pattern"
            )
            details["matchLimitReached"] = effective_limit
        if truncation.get("truncated"):
            notices.append(f"{format_size(DEFAULT_MAX_BYTES)} limit reached")
            details["truncation"] = truncation
        if lines_truncated:
            notices.append(
                f"Some lines truncated to {GREP_MAX_LINE_LENGTH} chars. Use read tool to see full lines"
            )
            details["linesTruncated"] = True
        if notices:
            output += f"\n\n[{'. '.join(notices)}]"
        return {
            "content": [{"type": "text", "text": output}],
            "details": details if details else None,
        }

    def render_call(args: Any, theme: Theme, context: ToolRenderContext) -> Text:
        text = get_field(context, "lastComponent")
        if text is None:
            text = Text("", 0, 0)
        text.set_text(format_grep_call(args, theme))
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
            format_grep_result(
                result, options, theme, get_field(context, "show_images")
            )
        )
        return text

    return {
        "name": "grep",
        "label": "grep",
        "description": (
            "Search file contents for a pattern. Returns matching lines with file paths and line numbers. "
            f"Respects .gitignore. Output is truncated to {DEFAULT_LIMIT} matches or "
            f"{DEFAULT_MAX_BYTES // 1024}KB (whichever is hit first). "
            f"Long lines are truncated to {GREP_MAX_LINE_LENGTH} chars."
        ),
        "promptSnippet": "Search file contents for patterns (respects .gitignore)",
        "parameters": GREP_SCHEMA,
        "execute": execute,
        "renderCall": render_call,
        "renderResult": render_result,
    }


def create_grep_tool(cwd: str, options: GrepToolOptions | None = None) -> Any:
    return wrap_tool_definition(create_grep_tool_definition(cwd, options))

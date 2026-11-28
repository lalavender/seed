"""目录列表工具。"""

import os
from typing import TYPE_CHECKING, Any, Protocol, TypedDict

from ui.tui import Text

from .path_utils import resolve_to_cwd
from .render_utils import coerce_str, get_field, get_text_output, render_tool_path
from .tool_definition_wrapper import wrap_tool_definition
from .tool_utils import await_maybe, check_aborted
from .truncate import DEFAULT_MAX_BYTES, format_size, truncate_head

if TYPE_CHECKING:
    from coding_agent.core.extensions.types import (
        ToolDefinition,
        ToolRenderContext,
        ToolRenderResultOptions,
    )
    from coding_agent.modes.interactive.theme.theme import Theme

LS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": "Directory to list (default: current directory)",
        },
        "limit": {
            "type": "number",
            "description": "Maximum number of entries to return (default: 500)",
        },
    },
}

DEFAULT_LIMIT = 500


class LsToolInput(TypedDict, total=False):
    path: str
    limit: int


class LsToolDetails(TypedDict, total=False):
    truncation: dict[str, Any]
    entryLimitReached: int


class LsStatResult(Protocol):
    def is_directory(self) -> bool: ...


class LsOperations(TypedDict):
    """Pluggable operations for the ls tool (override for remote systems)."""

    exists: Any
    stat: Any
    readdir: Any


def _default_stat(path: str) -> dict[str, Any]:
    import stat as stat_module

    info = os.stat(path)
    return {"isDirectory": lambda: stat_module.S_ISDIR(info.st_mode)}


def _default_readdir(path: str) -> list[str]:
    return sorted(os.listdir(path))


DEFAULT_LS_OPERATIONS: LsOperations = {
    "exists": os.path.exists,
    "stat": _default_stat,
    "readdir": _default_readdir,
}


class LsToolOptions(TypedDict, total=False):
    operations: LsOperations


def format_ls_call(args: Any, theme: Theme, cwd: str) -> str:
    limit = get_field(args, "limit")
    path_display = render_tool_path(
        coerce_str(get_field(args, "path")), theme, cwd, {"emptyFallback": "."}
    )
    text = f"{theme.fg('toolTitle', theme.bold('ls'))} {path_display}"
    if limit is not None:
        text += theme.fg("toolOutput", f" (limit {limit})")
    return text


def format_ls_result(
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
    entry_limit = details.get("entryLimitReached")
    truncation = details.get("truncation")
    if entry_limit or (truncation and truncation.get("truncated")):
        warnings: list[str] = []
        if entry_limit:
            warnings.append(f"{entry_limit} entries limit")
        if truncation and truncation.get("truncated"):
            warnings.append(
                f"{format_size(truncation.get('maxBytes') or DEFAULT_MAX_BYTES)} limit"
            )
        text += "\n" + theme.fg("warning", f"[Truncated: {', '.join(warnings)}]")
    return text


def create_ls_tool_definition(
    cwd: str, options: LsToolOptions | None = None
) -> ToolDefinition:
    options = options or {}
    ops = options.get("operations") or DEFAULT_LS_OPERATIONS

    async def execute(
        _tool_call_id: str,
        params: dict[str, Any],
        signal: Any = None,
        _on_update: Any = None,
        _ctx: Any = None,
    ) -> dict[str, Any]:
        check_aborted(signal)
        dir_path = resolve_to_cwd(params.get("path") or ".", cwd)
        effective_limit = params.get("limit")
        if effective_limit is None:
            effective_limit = DEFAULT_LIMIT

        # Check if path exists.
        if not await await_maybe(ops["exists"](dir_path)):
            raise RuntimeError(f"Path not found: {dir_path}")

        # Check if path is a directory.
        stat = await await_maybe(ops["stat"](dir_path))
        if not stat["isDirectory"]():
            raise RuntimeError(f"Not a directory: {dir_path}")

        # Read directory entries.
        try:
            entries = await await_maybe(ops["readdir"](dir_path))
        except OSError as error:
            raise RuntimeError(f"Cannot read directory: {error}") from error

        # Sort alphabetically, case-insensitive.
        entries = sorted(entries, key=lambda entry: entry.lower())

        # Format entries with directory indicators.
        results: list[str] = []
        entry_limit_reached = False
        for entry in entries:
            if len(results) >= effective_limit:
                entry_limit_reached = True
                break

            full_path = os.path.join(dir_path, entry)
            suffix = ""
            try:
                entry_stat = await await_maybe(ops["stat"](full_path))
                if entry_stat["isDirectory"]():
                    suffix = "/"
            except OSError, RuntimeError:
                # Skip entries we cannot stat.
                continue
            results.append(entry + suffix)

        check_aborted(signal)

        if len(results) == 0:
            return {
                "content": [{"type": "text", "text": "(empty directory)"}],
                "details": None,
            }

        raw_output = "\n".join(results)
        # Apply byte truncation. There is no separate line limit because entry count is already capped.
        truncation = truncate_head(raw_output, {"maxLines": 2**53 - 1})
        output = truncation["content"]
        details: LsToolDetails = {}
        # Build actionable notices for truncation and entry limits.
        notices: list[str] = []
        if entry_limit_reached:
            notices.append(
                f"{effective_limit} entries limit reached. Use limit={effective_limit * 2} for more"
            )
            details["entryLimitReached"] = effective_limit
        if truncation.get("truncated"):
            notices.append(f"{format_size(DEFAULT_MAX_BYTES)} limit reached")
            details["truncation"] = truncation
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
        text.set_text(format_ls_call(args, theme, get_field(context, "cwd")))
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
            format_ls_result(result, options, theme, get_field(context, "show_images"))
        )
        return text

    return {
        "name": "ls",
        "label": "ls",
        "description": (
            "List directory contents. Returns entries sorted alphabetically, with '/' suffix for directories. "
            f"Includes dotfiles. Output is truncated to {DEFAULT_LIMIT} entries or "
            f"{DEFAULT_MAX_BYTES // 1024}KB (whichever is hit first)."
        ),
        "promptSnippet": "List directory contents",
        "parameters": LS_SCHEMA,
        "execute": execute,
        "render_call": render_call,
        "render_result": render_result,
    }


def create_ls_tool(cwd: str, options: LsToolOptions | None = None) -> Any:
    return wrap_tool_definition(create_ls_tool_definition(cwd, options))

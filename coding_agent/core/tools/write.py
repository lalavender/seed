"""Create or overwrite files.

Deviation: the ``Theme`` helpers and keybinding hints come from modules other
groups port (``modes.interactive.*``); they are imported lazily inside the
renderers so this module stays importable before those land.
"""

import asyncio
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from ui.tui import Container, Text

from .file_mutation_queue import with_file_mutation_queue
from .path_utils import resolve_to_cwd
from .render_utils import (
    coerce_str,
    get_field,
    normalize_display_text,
    render_tool_path,
    replace_tabs,
)
from .tool_definition_wrapper import wrap_tool_definition
from .tool_utils import check_aborted

if TYPE_CHECKING:
    from coding_agent.core.extensions.types import (
        ToolDefinition,
        ToolRenderContext,
        ToolRenderResultOptions,
    )
    from coding_agent.modes.interactive.theme.theme import Theme

WRITE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": "Path to the file to write (relative or absolute)",
        },
        "content": {"type": "string", "description": "Content to write to the file"},
    },
    "required": ["path", "content"],
}


class WriteToolInput(TypedDict, total=False):
    path: str
    content: str


class WriteOperations(TypedDict, total=False):
    """Pluggable operations for the write tool (override for remote systems)."""

    writeFile: Any
    mkdir: Any


async def _default_write_file(absolute_path: str, content: str) -> None:
    await asyncio.to_thread(
        Path(absolute_path).write_text, content, encoding="utf-8", newline=""
    )


async def _default_mkdir(dir: str) -> None:
    os.makedirs(dir, exist_ok=True)


DEFAULT_WRITE_OPERATIONS: WriteOperations = {
    "writeFile": _default_write_file,
    "mkdir": _default_mkdir,
}


class WriteToolOptions(TypedDict, total=False):
    operations: WriteOperations


class WriteHighlightCache(TypedDict):
    raw_path: str | None
    lang: str
    raw_content: str
    normalized_lines: list[str]
    highlighted_lines: list[str]


class WriteCallRenderComponent(Text):
    """``Text`` that also keeps the incremental highlight cache."""

    def __init__(self) -> None:
        super().__init__("", 0, 0)
        self.cache: WriteHighlightCache | None = None


WRITE_PARTIAL_FULL_HIGHLIGHT_LINES = 50


def _highlight_code() -> Any:
    from coding_agent.modes.interactive.theme.theme import highlight_code

    return highlight_code


def _get_language_from_path() -> Any:
    from coding_agent.modes.interactive.theme.theme import get_language_from_path

    return get_language_from_path


def highlight_single_line(line: str, lang: str) -> str:
    highlighted = _highlight_code()(line, lang)
    return highlighted[0] if highlighted else ""


def refresh_write_highlight_prefix(cache: WriteHighlightCache) -> None:
    prefix_count = min(
        WRITE_PARTIAL_FULL_HIGHLIGHT_LINES, len(cache["normalized_lines"])
    )
    if prefix_count == 0:
        return
    prefix_source = "\n".join(cache["normalized_lines"][:prefix_count])
    prefix_highlighted = _highlight_code()(prefix_source, cache["lang"])
    for i in range(prefix_count):
        cache["highlighted_lines"][i] = (
            prefix_highlighted[i]
            if i < len(prefix_highlighted)
            else highlight_single_line(
                cache["normalized_lines"][i]
                if i < len(cache["normalized_lines"])
                else "",
                cache["lang"],
            )
        )


def rebuild_write_highlight_cache_full(
    raw_path: str | None, file_content: str
) -> WriteHighlightCache | None:
    lang = _get_language_from_path()(raw_path) if raw_path else None
    if not lang:
        return None
    display_content = normalize_display_text(file_content)
    normalized = replace_tabs(display_content)
    return WriteHighlightCache(
        raw_path=raw_path,
        lang=lang,
        raw_content=file_content,
        normalized_lines=normalized.split("\n"),
        highlighted_lines=_highlight_code()(normalized, lang),
    )


def update_write_highlight_cache_incremental(
    cache: WriteHighlightCache | None,
    raw_path: str | None,
    file_content: str,
) -> WriteHighlightCache | None:
    lang = _get_language_from_path()(raw_path) if raw_path else None
    if not lang:
        return None
    if not cache:
        return rebuild_write_highlight_cache_full(raw_path, file_content)
    if cache["lang"] != lang or cache["raw_path"] != raw_path:
        return rebuild_write_highlight_cache_full(raw_path, file_content)
    if not file_content.startswith(cache["raw_content"]):
        return rebuild_write_highlight_cache_full(raw_path, file_content)
    if len(file_content) == len(cache["raw_content"]):
        return cache

    delta_raw = file_content[len(cache["raw_content"]) :]
    delta_display = normalize_display_text(delta_raw)
    delta_normalized = replace_tabs(delta_display)
    cache["raw_content"] = file_content
    if len(cache["normalized_lines"]) == 0:
        cache["normalized_lines"].append("")
        cache["highlighted_lines"].append("")

    segments = delta_normalized.split("\n")
    last_index = len(cache["normalized_lines"]) - 1
    cache["normalized_lines"][last_index] += segments[0]
    cache["highlighted_lines"][last_index] = highlight_single_line(
        cache["normalized_lines"][last_index], cache["lang"]
    )
    for i in range(1, len(segments)):
        cache["normalized_lines"].append(segments[i])
        cache["highlighted_lines"].append(
            highlight_single_line(segments[i], cache["lang"])
        )
    refresh_write_highlight_prefix(cache)
    return cache


def trim_trailing_empty_lines(lines: list[str]) -> list[str]:
    end = len(lines)
    while end > 0 and lines[end - 1] == "":
        end -= 1
    return lines[:end]


def format_write_call(
    args: Any,
    options: ToolRenderResultOptions,
    theme: Theme,
    cache: WriteHighlightCache | None,
    cwd: str,
) -> str:
    from coding_agent.modes.interactive.components.keybinding_hints import expand_hint

    raw_path = get_field(args, "file_path")
    if raw_path is None:
        raw_path = get_field(args, "path")
    raw_path = coerce_str(raw_path)
    file_content = coerce_str(get_field(args, "content"))
    path_display = render_tool_path(raw_path, theme, cwd)
    text = f"{theme.fg('toolTitle', theme.bold('write'))} {path_display}"

    if file_content is None:
        text += f"\n\n{theme.fg('error', '[invalid content arg - expected string]')}"
    elif file_content:
        lang = _get_language_from_path()(raw_path) if raw_path else None
        if lang:
            normalized_content = replace_tabs(normalize_display_text(file_content))
            rendered_lines = (
                cache["highlighted_lines"]
                if cache
                else _highlight_code()(normalized_content, lang)
            )
        else:
            rendered_lines = normalize_display_text(file_content).split("\n")
        lines = trim_trailing_empty_lines(rendered_lines)
        total_lines = len(lines)
        max_lines = len(lines) if get_field(options, "expanded") else 10
        display_lines = lines[:max_lines]
        remaining = len(lines) - max_lines
        text += "\n\n" + "\n".join(
            line if lang else theme.fg("toolOutput", replace_tabs(line))
            for line in display_lines
        )
        if remaining > 0:
            text += (
                theme.fg(
                    "muted", f"\n... ({remaining} more lines, {total_lines} total,"
                )
                + " "
                + expand_hint("to expand")
                + theme.fg("muted", ")")
            )

    return text


def format_write_result(result: dict[str, Any], theme: Theme) -> str | None:
    if not get_field(result, "isError"):
        return None
    output = "\n".join(
        block.get("text") or ""
        for block in (get_field(result, "content") or [])
        if block.get("type") == "text"
    )
    if not output:
        return None
    return "\n" + theme.fg("error", output)


def create_write_tool_definition(
    cwd: str, options: WriteToolOptions | None = None
) -> ToolDefinition:
    options = options or {}
    ops = options.get("operations") or DEFAULT_WRITE_OPERATIONS

    async def execute(
        _tool_call_id: str,
        params: dict[str, Any],
        signal: Any = None,
        _on_update: Any = None,
        _ctx: Any = None,
    ) -> dict[str, Any]:
        path = params["path"]
        content = params["content"]
        absolute_path = resolve_to_cwd(path, cwd)
        dir = os.path.dirname(absolute_path)

        async def mutate() -> dict[str, Any]:
            # Do not reject from an abort event listener here: that would release the
            # mutation queue while an in-flight filesystem operation may still finish.
            # Checking signal.aborted after each await observes the same aborts while
            # keeping the queue locked until the current operation has settled.
            check_aborted(signal)
            # Create parent directories if needed.
            await ops["mkdir"](dir)
            check_aborted(signal)

            # Write the file contents.
            await ops["writeFile"](absolute_path, content)
            check_aborted(signal)

            return {
                "content": [
                    {
                        "type": "text",
                        "text": f"Successfully wrote {len(content)} bytes to {path}",
                    }
                ],
                "details": None,
            }

        return await with_file_mutation_queue(absolute_path, mutate)

    def render_call(args: Any, theme: Theme, context: ToolRenderContext) -> Text:
        raw_path = get_field(args, "file_path")
        if raw_path is None:
            raw_path = get_field(args, "path")
        raw_path = coerce_str(raw_path)
        file_content = coerce_str(get_field(args, "content"))
        component = get_field(context, "lastComponent")
        if component is None:
            component = WriteCallRenderComponent()
        if file_content is not None:
            component.cache = (
                rebuild_write_highlight_cache_full(raw_path, file_content)
                if get_field(context, "argsComplete")
                else update_write_highlight_cache_incremental(
                    component.cache, raw_path, file_content
                )
            )
        else:
            component.cache = None
        component.set_text(
            format_write_call(
                args,
                {
                    "expanded": get_field(context, "expanded"),
                    "isPartial": get_field(context, "isPartial"),
                },
                theme,
                component.cache,
                get_field(context, "cwd"),
            )
        )
        return component

    def render_result(
        result: dict[str, Any],
        _options: ToolRenderResultOptions,
        theme: Theme,
        context: ToolRenderContext,
    ) -> Text | Container:
        output = format_write_result(
            {**result, "isError": get_field(context, "isError")}, theme
        )
        if not output:
            component = get_field(context, "lastComponent")
            if component is None or not isinstance(component, Container):
                component = Container()
            component.clear()
            return component
        text = get_field(context, "lastComponent")
        if text is None:
            text = Text("", 0, 0)
        text.set_text(output)
        return text

    return {
        "name": "write",
        "label": "write",
        "description": (
            "Write content to a file. Creates the file if it doesn't exist, overwrites if it does. "
            "Automatically creates parent directories."
        ),
        "promptSnippet": "Create or overwrite files",
        "promptGuidelines": ["Use write only for new files or complete rewrites."],
        "parameters": WRITE_SCHEMA,
        "execute": execute,
        "renderCall": render_call,
        "renderResult": render_result,
    }


def create_write_tool(cwd: str, options: WriteToolOptions | None = None) -> Any:
    return wrap_tool_definition(create_write_tool_definition(cwd, options))

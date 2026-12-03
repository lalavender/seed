"""文件读取工具。"""

import asyncio
import base64
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from agent.harness.utils.truncate import utf8_byte_length
from ui.tui import Text

from ...config import get_readme_path
from ...utils.ansi import BOLD_OFF, BOLD_ON
from ...utils.image_resize import format_dimension_note, resize_image
from ...utils.mime import detect_supported_image_mime_type_from_file
from ...utils.paths import format_path_relative_to_cwd_or_absolute, to_posix_path
from .path_utils import resolve_read_path_async, resolve_to_cwd
from .render_utils import (
    coerce_str,
    get_field,
    get_text_output,
    render_tool_path,
    replace_tabs,
)
from .tool_definition_wrapper import wrap_tool_definition
from .tool_utils import check_aborted
from .truncate import (
    DEFAULT_MAX_BYTES,
    DEFAULT_MAX_LINES,
    TruncationResult,
    format_size,
    truncate_head,
)

if TYPE_CHECKING:
    from coding_agent.core.extensions.types import (
        ToolDefinition,
        ToolRenderContext,
        ToolRenderResultOptions,
    )
    from coding_agent.modes.interactive.theme.theme import Theme

READ_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": "Path to the file to read (relative or absolute)",
        },
        "offset": {
            "type": "number",
            "description": "Line number to start reading from (1-indexed)",
        },
        "limit": {"type": "number", "description": "Maximum number of lines to read"},
    },
    "required": ["path"],
}


class ReadToolInput(TypedDict, total=False):
    path: str
    offset: int
    limit: int


class ReadToolDetails(TypedDict, total=False):
    truncation: TruncationResult


class CompactReadClassification(TypedDict):
    kind: str  # "docs" | "resource" | "skill"
    label: str


COMPACT_RESOURCE_FILE_NAMES = {"AGENTS.md", "AGENTS.MD", "CLAUDE.md", "CLAUDE.MD"}


class ReadOperations(TypedDict, total=False):
    """Pluggable operations for the read tool (override for remote filesystems)."""

    readFile: Any
    access: Any
    detectImageMimeType: Any


async def _default_read_file(absolute_path: str) -> bytes:
    return await asyncio.to_thread(Path(absolute_path).read_bytes)


async def _default_access(absolute_path: str) -> None:
    os.stat(absolute_path)  # raises FileNotFoundError with an errno when missing
    if not os.access(absolute_path, os.R_OK):
        raise PermissionError(13, "EACCES: permission denied", absolute_path)


DEFAULT_READ_OPERATIONS: ReadOperations = {
    "readFile": _default_read_file,
    "access": _default_access,
    "detectImageMimeType": detect_supported_image_mime_type_from_file,
}


class ReadToolOptions(TypedDict, total=False):
    autoResizeImages: bool
    operations: ReadOperations


_SEP = os.sep


def format_read_line_range(args: Any, theme: Theme) -> str:
    offset = get_field(args, "offset")
    limit = get_field(args, "limit")
    if offset is None and limit is None:
        return ""
    start_line = offset if offset is not None else 1
    end_line = f"-{start_line + limit - 1}" if limit is not None else ""
    return theme.fg("warning", f":{start_line}{end_line}")


def format_read_call(args: Any, theme: Theme, cwd: str) -> str:
    raw_path = get_field(args, "file_path")
    if raw_path is None:
        raw_path = get_field(args, "path")
    path_display = render_tool_path(coerce_str(raw_path), theme, cwd)
    return f"{theme.fg('toolTitle', theme.bold('read'))} {path_display}{format_read_line_range(args, theme)}"


def trim_trailing_empty_lines(lines: list[str]) -> list[str]:
    end = len(lines)
    while end > 0 and lines[end - 1] == "":
        end -= 1
    return lines[:end]


def get_non_vision_image_note(model: Any) -> str | None:
    if model is None or "image" in (get_field(model, "input") or []):
        return None
    return "[Current model does not support images. The image will be omitted from this request.]"


def get_pi_docs_classification(absolute_path: str) -> CompactReadClassification | None:
    package_root = os.path.dirname(get_readme_path())
    relative_path = os.path.relpath(
        os.path.abspath(absolute_path), os.path.abspath(package_root)
    )
    if (
        relative_path == ""
        or relative_path == ".."
        or relative_path.startswith(f"..{_SEP}")
    ):
        return None

    label = to_posix_path(relative_path)
    if label == "README.md" or label.startswith(("docs/", "examples/")):
        return CompactReadClassification(kind="docs", label=label)
    return None


def get_compact_read_classification(
    args: Any, cwd: str
) -> CompactReadClassification | None:
    raw_path = get_field(args, "file_path")
    if raw_path is None:
        raw_path = get_field(args, "path")
    if not raw_path:
        return None

    absolute_path = resolve_to_cwd(raw_path, cwd)
    file_name = os.path.basename(absolute_path)
    if file_name == "SKILL.md":
        return CompactReadClassification(
            kind="skill",
            label=os.path.basename(os.path.dirname(absolute_path)) or file_name,
        )

    docs_classification = get_pi_docs_classification(absolute_path)
    if docs_classification:
        return docs_classification

    if file_name in COMPACT_RESOURCE_FILE_NAMES:
        return CompactReadClassification(
            kind="resource",
            label=format_path_relative_to_cwd_or_absolute(absolute_path, cwd),
        )

    return None


def format_compact_read_call(
    classification: CompactReadClassification, args: Any, theme: Theme
) -> str:
    from coding_agent.modes.interactive.components.keybinding_hints import (
        expand_hint as format_expand_hint,
    )

    expand_hint_text = " (" + format_expand_hint("to expand") + ")"
    if classification["kind"] == "skill":
        return (
            theme.fg("customMessageLabel", BOLD_ON + "[skill]" + BOLD_OFF + " ")
            + theme.fg("customMessageText", classification["label"])
            + format_read_line_range(args, theme)
            + expand_hint_text
        )

    return (
        theme.fg("toolTitle", theme.bold(f"read {classification['kind']}"))
        + " "
        + theme.fg("accent", classification["label"])
        + format_read_line_range(args, theme)
        + expand_hint_text
    )


def format_read_result(
    args: Any,
    result: dict[str, Any],
    options: ToolRenderResultOptions,
    theme: Theme,
    show_images: bool,
    _cwd: str,
    is_error: bool,
) -> str:
    if not get_field(options, "expanded") and not is_error:
        return ""

    from coding_agent.modes.interactive.components.keybinding_hints import expand_hint
    from coding_agent.modes.interactive.theme.theme import (
        get_language_from_path,
        highlight_code,
    )

    raw_path = get_field(args, "file_path")
    if raw_path is None:
        raw_path = get_field(args, "path")
    output = get_text_output(result, show_images)
    lang = get_language_from_path(raw_path) if raw_path else None
    rendered_lines = (
        highlight_code(replace_tabs(output), lang) if lang else output.split("\n")
    )
    lines = trim_trailing_empty_lines(rendered_lines)
    max_lines = len(lines) if get_field(options, "expanded") else 10
    display_lines = lines[:max_lines]
    remaining = len(lines) - max_lines
    text = "\n" + "\n".join(
        (replace_tabs(line) if lang else theme.fg("toolOutput", replace_tabs(line)))
        for line in display_lines
    )
    if remaining > 0:
        text += (
            theme.fg("muted", f"\n... ({remaining} more lines,")
            + " "
            + expand_hint("to expand")
            + theme.fg("muted", ")")
        )

    truncation = get_field(get_field(result, "details"), "truncation")
    if truncation and truncation.get("truncated"):
        max_bytes = truncation.get("maxBytes") or DEFAULT_MAX_BYTES
        if truncation.get("firstLineExceedsLimit"):
            text += "\n" + theme.fg(
                "warning", f"[First line exceeds {format_size(max_bytes)} limit]"
            )
        elif truncation.get("truncatedBy") == "lines":
            text += "\n" + theme.fg(
                "warning",
                f"[Truncated: showing {truncation['outputLines']} of {truncation['totalLines']} lines "
                f"({truncation.get('max_lines') or DEFAULT_MAX_LINES} line limit)]",
            )
        else:
            text += "\n" + theme.fg(
                "warning",
                f"[Truncated: {truncation['outputLines']} lines shown ({format_size(max_bytes)} limit)]",
            )
    return text


def create_read_tool_definition(
    cwd: str, options: ReadToolOptions | None = None
) -> ToolDefinition:
    options = options or {}
    auto_resize_images = options.get("autoResizeImages", True)
    ops = options.get("operations") or DEFAULT_READ_OPERATIONS

    async def execute(
        _tool_call_id: str,
        params: dict[str, Any],
        signal: Any = None,
        _on_update: Any = None,
        ctx: Any = None,
    ) -> dict[str, Any]:
        check_aborted(signal)
        path = params["path"]
        offset = params.get("offset")
        limit = params.get("limit")

        absolute_path = await resolve_read_path_async(path, cwd)
        check_aborted(signal)
        # Check if file exists and is readable.
        await ops["access"](absolute_path)
        check_aborted(signal)
        mime_type = (
            await ops["detectImageMimeType"](absolute_path)
            if ops.get("detectImageMimeType")
            else None
        )
        content: list[dict[str, Any]]
        details: ReadToolDetails | None = None
        non_vision_image_note = get_non_vision_image_note(get_field(ctx, "model"))

        if mime_type:
            # Read image as binary.
            buffer = await ops["readFile"](absolute_path)
            if auto_resize_images:
                # Resize image if needed before sending it back to the model.
                resized = await resize_image(buffer, mime_type)
                if not resized:
                    text_note = (
                        f"Read image file [{mime_type}]\n"
                        "[Image omitted: could not be resized below the inline image size limit.]"
                    )
                    if non_vision_image_note:
                        text_note += f"\n{non_vision_image_note}"
                    content = [{"type": "text", "text": text_note}]
                else:
                    dimension_note = format_dimension_note(resized)
                    text_note = f"Read image file [{resized['mimeType']}]"
                    if dimension_note:
                        text_note += f"\n{dimension_note}"
                    if non_vision_image_note:
                        text_note += f"\n{non_vision_image_note}"
                    content = [
                        {"type": "text", "text": text_note},
                        {
                            "type": "image",
                            "data": resized["data"],
                            "mimeType": resized["mimeType"],
                        },
                    ]
            else:
                text_note = f"Read image file [{mime_type}]"
                if non_vision_image_note:
                    text_note += f"\n{non_vision_image_note}"
                content = [
                    {"type": "text", "text": text_note},
                    {
                        "type": "image",
                        "data": base64.b64encode(buffer).decode("ascii"),
                        "mimeType": mime_type,
                    },
                ]
        else:
            # Read text content.
            buffer = await ops["readFile"](absolute_path)
            text_content = buffer.decode("utf-8", "replace")
            all_lines = text_content.split("\n")
            # Apply offset if specified. Convert from 1-indexed input to 0-indexed array access.
            start_line = max(0, offset - 1) if offset else 0
            start_line_display = start_line + 1
            # Check if offset is out of bounds.
            if start_line >= len(all_lines):
                raise RuntimeError(
                    f"Offset {offset} is beyond end of file ({len(all_lines)} lines total)"
                )
            user_limited_lines: int | None
            # If limit is specified by the user, honor it first. Otherwise truncate_head decides.
            if limit is not None:
                end_line = min(start_line + limit, len(all_lines))
                selected_content = "\n".join(all_lines[start_line:end_line])
                user_limited_lines = end_line - start_line
            else:
                selected_content = "\n".join(all_lines[start_line:])
                user_limited_lines = None
            # Apply truncation, respecting both line and byte limits.
            truncation = truncate_head(selected_content)
            if truncation.get("firstLineExceedsLimit"):
                # First line alone exceeds the byte limit. Point the model at a bash fallback.
                first_line_size = format_size(utf8_byte_length(all_lines[start_line]))
                output_text = (
                    f"[Line {start_line_display} is {first_line_size}, exceeds {format_size(DEFAULT_MAX_BYTES)} limit. "
                    f"Use bash: sed -n '{start_line_display}p' {path} | head -c {DEFAULT_MAX_BYTES}]"
                )
                details = ReadToolDetails(truncation=truncation)
            elif truncation.get("truncated"):
                # Truncation occurred. Build an actionable continuation notice.
                output_lines = truncation.get("outputLines")
                end_line_display = (
                    start_line_display
                    + (output_lines if output_lines is not None else 0)
                    - 1
                )
                next_offset = end_line_display + 1
                output_text = truncation.get("content") or ""
                if truncation.get("truncatedBy") == "lines":
                    output_text += (
                        f"\n\n[Showing lines {start_line_display}-{end_line_display} of {len(all_lines)}. "
                        f"Use offset={next_offset} to continue.]"
                    )
                else:
                    output_text += (
                        f"\n\n[Showing lines {start_line_display}-{end_line_display} of {len(all_lines)} "
                        f"({format_size(DEFAULT_MAX_BYTES)} limit). Use offset={next_offset} to continue.]"
                    )
                details = ReadToolDetails(truncation=truncation)
            elif (
                user_limited_lines is not None
                and start_line + user_limited_lines < len(all_lines)
            ):
                # User-specified limit stopped early, but the file still has more content.
                remaining = len(all_lines) - (start_line + user_limited_lines)
                next_offset = start_line + user_limited_lines + 1
                output_text = (
                    f"{truncation.get('content') or ''}\n\n"
                    f"[{remaining} more lines in file. Use offset={next_offset} to continue.]"
                )
            else:
                # No truncation and no remaining user-limited content.
                output_text = truncation.get("content") or ""
            content = [{"type": "text", "text": output_text}]

        check_aborted(signal)
        return {"content": content, "details": details}

    def render_call(args: Any, theme: Theme, context: ToolRenderContext) -> Text:
        text = get_field(context, "lastComponent")
        if text is None:
            text = Text("", 0, 0)
        classification = (
            None
            if get_field(context, "expanded")
            else get_compact_read_classification(args, get_field(context, "cwd"))
        )
        text.set_text(
            format_compact_read_call(classification, args, theme)
            if classification
            else format_read_call(args, theme, get_field(context, "cwd"))
        )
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
            format_read_result(
                get_field(context, "args"),
                result,
                options,
                theme,
                get_field(context, "show_images"),
                get_field(context, "cwd"),
                get_field(context, "isError"),
            )
        )
        return text

    return {
        "name": "read",
        "label": "read",
        "description": (
            "Read the contents of a file. Supports text files and images (jpg, png, gif, webp). "
            "Images are sent as attachments. For text files, output is truncated to "
            f"{DEFAULT_MAX_LINES} lines or {DEFAULT_MAX_BYTES // 1024}KB (whichever is hit first). "
            "Use offset/limit for large files. When you need the full file, continue with offset until complete."
        ),
        "promptSnippet": "Read file contents",
        "promptGuidelines": ["Use read to examine files instead of cat or sed."],
        "parameters": READ_SCHEMA,
        "execute": execute,
        "renderCall": render_call,
        "renderResult": render_result,
    }


def create_read_tool(cwd: str, options: ReadToolOptions | None = None) -> Any:
    return wrap_tool_definition(create_read_tool_definition(cwd, options))

"""文件编辑工具。"""

import asyncio
import builtins
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from ui.tui import Box, Container, Spacer, Text

from .edit_diff import (
    AppliedEditsResult,
    Edit,
    EditDiffResult,
    apply_edits_to_normalized_content,
    compute_edits_diff,
    detect_line_ending,
    generate_diff_string,
    generate_unified_patch,
    node_error_code,
    normalize_to_lf,
    restore_line_endings,
    strip_bom,
)
from .file_mutation_queue import with_file_mutation_queue
from .path_utils import resolve_to_cwd
from .render_utils import coerce_str, get_field, render_tool_path
from .tool_definition_wrapper import wrap_tool_definition
from .tool_utils import check_aborted

if TYPE_CHECKING:
    from coding_agent.core.extensions.types import ToolDefinition, ToolRenderContext
    from coding_agent.modes.interactive.theme.theme import Theme

EditPreview = Any  # EditDiffResult | EditDiffError

REPLACE_EDIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "oldText": {
            "type": "string",
            "description": (
                "Exact text for one targeted replacement. It must be unique in the original file and must "
                "not overlap with any other edits[].oldText in the same call."
            ),
        },
        "newText": {
            "type": "string",
            "description": "Replacement text for this targeted edit.",
        },
    },
    "required": ["oldText", "newText"],
    "additionalProperties": False,
}

EDIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": "Path to the file to edit (relative or absolute)",
        },
        "edits": {
            "type": "array",
            "items": REPLACE_EDIT_SCHEMA,
            "description": (
                "One or more targeted replacements. Each edit is matched against the original file, not "
                "incrementally. Do not include overlapping or nested edits. If two changes touch the same "
                "block or nearby lines, merge them into one edit instead."
            ),
        },
    },
    "required": ["path", "edits"],
    "additionalProperties": False,
}


class EditToolInput(TypedDict, total=False):
    path: str
    edits: list[Edit]


class EditToolDetails(TypedDict, total=False):
    diff: str
    patch: str
    firstChangedLine: int


class EditOperations(TypedDict, total=False):
    """Pluggable operations for the edit tool (override for remote systems)."""

    readFile: Any
    writeFile: Any
    access: Any


async def _default_read_file(absolute_path: str) -> bytes:
    return await asyncio.to_thread(Path(absolute_path).read_bytes)


async def _default_write_file(absolute_path: str, content: str) -> None:
    await asyncio.to_thread(
        Path(absolute_path).write_text, content, encoding="utf-8", newline=""
    )


async def _default_access(absolute_path: str) -> None:
    os.stat(absolute_path)  # raises FileNotFoundError with an errno when missing
    if not (os.access(absolute_path, os.R_OK) and os.access(absolute_path, os.W_OK)):
        raise PermissionError(13, "EACCES: permission denied", absolute_path)


DEFAULT_EDIT_OPERATIONS: EditOperations = {
    "readFile": _default_read_file,
    "writeFile": _default_write_file,
    "access": _default_access,
}


class EditToolOptions(TypedDict, total=False):
    operations: EditOperations


def prepare_edit_arguments(input: Any) -> Any:
    """Normalize legacy/stringly edit arguments (``edits`` JSON string, oldText/newText)."""
    if not isinstance(input, dict):
        return input

    # Some models send edits as a JSON string instead of an array.
    if isinstance(input.get("edits"), str):
        try:
            parsed = json.loads(input["edits"])
            if isinstance(parsed, list):
                input["edits"] = parsed
        except ValueError:
            pass

    if not isinstance(input.get("oldText"), str) or not isinstance(
        input.get("newText"), str
    ):
        return input

    edits = list(input["edits"]) if isinstance(input.get("edits"), list) else []
    edits.append(Edit(oldText=input["oldText"], newText=input["newText"]))
    rest = {
        key: value for key, value in input.items() if key not in ("oldText", "newText")
    }
    return {**rest, "edits": edits}


def validate_edit_input(input: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(input.get("edits"), list) or len(input["edits"]) == 0:
        raise RuntimeError(
            "Edit tool input is invalid. edits must contain at least one replacement."
        )
    return {"path": input.get("path"), "edits": input["edits"]}


class EditRenderState(TypedDict, total=False):
    """call 与 result 渲染之间共享的状态（``state["call_component"]``）。"""

    call_component: Any


class EditCallRenderComponent(Box):
    """``Box`` that also carries the settled diff preview."""

    def __init__(self) -> None:
        super().__init__(1, 1, lambda text: text)
        self.preview: EditPreview | None = None
        self.previewArgsKey: str | None = None
        self.previewPending = False
        self.settled_error = False


def create_edit_call_render_component() -> EditCallRenderComponent:
    return EditCallRenderComponent()


def get_edit_call_render_component(
    state: EditRenderState, last_component: Any
) -> EditCallRenderComponent:
    if isinstance(last_component, Box):
        component = last_component
        state["call_component"] = component
        return component
    if get_field(state, "call_component") is not None:
        return get_field(state, "call_component")
    component = create_edit_call_render_component()
    state["call_component"] = component
    return component


def get_renderable_preview_input(args: Any) -> dict[str, Any] | None:
    if not args:
        return None

    path = args.get("path") if isinstance(args, dict) else getattr(args, "path", None)
    if not isinstance(path, str):
        file_path = (
            args.get("file_path")
            if isinstance(args, dict)
            else getattr(args, "file_path", None)
        )
        path = file_path if isinstance(file_path, str) else None
    if not path:
        return None

    edits = get_field(args, "edits")
    if (
        isinstance(edits, list)
        and len(edits) > 0
        and all(
            isinstance(get_field(edit, "oldText"), str)
            and isinstance(get_field(edit, "newText"), str)
            for edit in edits
        )
    ):
        return {"path": path, "edits": edits}

    old_text_value = get_field(args, "oldText")
    new_text_value = get_field(args, "newText")
    if isinstance(old_text_value, str) and isinstance(new_text_value, str):
        return {
            "path": path,
            "edits": [Edit(oldText=old_text_value, newText=new_text_value)],
        }

    return None


def format_edit_call(args: Any, theme: Theme, cwd: str) -> str:
    raw_path = get_field(args, "file_path")
    if raw_path is None:
        raw_path = get_field(args, "path")
    path_display = render_tool_path(coerce_str(raw_path), theme, cwd)
    return f"{theme.fg('toolTitle', theme.bold('edit'))} {path_display}"


def format_edit_result(
    args: Any,
    preview: EditPreview | None,
    result: dict[str, Any],
    theme: Theme,
    is_error: bool,
) -> str | None:
    raw_path = get_field(args, "file_path")
    if raw_path is None:
        raw_path = get_field(args, "path")
    preview_diff = preview.get("diff") if preview and "error" not in preview else None
    preview_error = preview.get("error") if preview and "error" in preview else None
    if is_error:
        error_text = "\n".join(
            block.get("text") or ""
            for block in (get_field(result, "content") or [])
            if block.get("type") == "text"
        )
        if not error_text or error_text == preview_error:
            return None
        return theme.fg("error", error_text)

    result_diff = get_field(get_field(result, "details"), "diff")
    if result_diff and result_diff != preview_diff:
        from coding_agent.modes.interactive.components.diff import render_diff

        return render_diff(
            result_diff, {"filePath": raw_path if raw_path is not None else None}
        )

    return None


def get_edit_header_bg(
    preview: EditPreview | None,
    settled_error: bool | None,
    theme: Theme,
):
    if preview:
        if "error" in preview:
            return lambda text: theme.bg("toolErrorBg", text)
        return lambda text: theme.bg("toolSuccessBg", text)
    if settled_error:
        return lambda text: theme.bg("toolErrorBg", text)
    return lambda text: theme.bg("toolPendingBg", text)


def build_edit_call_component(
    component: EditCallRenderComponent,
    args: Any,
    theme: Theme,
    cwd: str,
) -> EditCallRenderComponent:
    component.set_bg_fn(
        get_edit_header_bg(component.preview, component.settled_error, theme)
    )
    component.clear()
    component.add_child(Text(format_edit_call(args, theme, cwd), 0, 0))

    if not component.preview:
        return component

    if "error" in component.preview:
        body = theme.fg("error", component.preview["error"])
    else:
        from coding_agent.modes.interactive.components.diff import render_diff

        body = render_diff(component.preview["diff"])
    component.add_child(Spacer(1))
    component.add_child(Text(body, 0, 0))
    return component


def set_edit_preview(
    component: EditCallRenderComponent, preview: EditPreview, args_key: str | None
) -> bool:
    current = component.preview
    if current is None:
        changed = True
    elif "error" in current and "error" in preview:
        changed = current["error"] != preview["error"]
    elif ("error" in current) != ("error" in preview):
        changed = True
    else:
        changed = current.get("diff") != preview.get("diff") or current.get(
            "firstChangedLine"
        ) != preview.get("firstChangedLine")
    component.preview = preview
    component.previewArgsKey = args_key
    component.previewPending = False
    return changed


def create_edit_tool_definition(
    cwd: str, options: EditToolOptions | None = None
) -> ToolDefinition:
    options = options or {}
    ops = options.get("operations") or DEFAULT_EDIT_OPERATIONS

    async def execute(
        _tool_call_id: str,
        input: dict[str, Any],
        signal: Any = None,
        _on_update: Any = None,
        _ctx: Any = None,
    ) -> dict[str, Any]:
        validated = validate_edit_input(input)
        path = validated["path"]
        edits = validated["edits"]
        absolute_path = resolve_to_cwd(path, cwd)

        async def mutate() -> dict[str, Any]:
            # Do not reject from an abort event listener here: that would release the
            # mutation queue while an in-flight filesystem operation may still finish.
            check_aborted(signal)
            try:
                # Check if file exists.
                await ops["access"](absolute_path)
            except OSError as error:
                check_aborted(signal)
                code = node_error_code(error)
                error_message = (
                    f"Error code: {code}" if code is not None else builtins.str(error)
                )
                raise RuntimeError(
                    f"Could not edit file: {path}. {error_message}."
                ) from error
            check_aborted(signal)

            # Read the file.
            buffer = await ops["readFile"](absolute_path)
            raw_content = (
                buffer.decode("utf-8", "replace")
                if isinstance(buffer, (bytes, bytearray))
                else builtins.str(buffer)
            )
            check_aborted(signal)

            # Strip BOM before matching. The model will not include an invisible BOM in oldText.
            stripped = strip_bom(raw_content)
            bom = stripped["bom"]
            content = stripped["text"]
            original_ending = detect_line_ending(content)
            normalized_content = normalize_to_lf(content)
            applied: AppliedEditsResult = apply_edits_to_normalized_content(
                normalized_content, edits, path
            )
            check_aborted(signal)

            final_content = bom + restore_line_endings(
                applied["newContent"], original_ending
            )
            await ops["writeFile"](absolute_path, final_content)
            check_aborted(signal)

            diff_result = generate_diff_string(
                applied["baseContent"], applied["newContent"]
            )
            patch = generate_unified_patch(
                path, applied["baseContent"], applied["newContent"]
            )
            return {
                "content": [
                    {
                        "type": "text",
                        "text": f"Successfully replaced {len(edits)} block(s) in {path}.",
                    }
                ],
                "details": {
                    "diff": diff_result.get("diff") or "",
                    "patch": patch,
                    "firstChangedLine": diff_result.get("firstChangedLine"),
                },
            }

        return await with_file_mutation_queue(absolute_path, mutate)

    def render_call(args: Any, theme: Theme, context: ToolRenderContext) -> Box:
        state = get_field(context, "state")
        if state is None:
            state = EditRenderState()
        component = get_edit_call_render_component(
            state, get_field(context, "last_component")
        )
        preview_input = get_renderable_preview_input(args)
        args_key = (
            json.dumps(
                {"path": preview_input["path"], "edits": preview_input["edits"]},
                default=str,
            )
            if preview_input
            else None
        )

        if component.previewArgsKey != args_key:
            component.preview = None
            component.previewArgsKey = args_key
            component.previewPending = False
            component.settled_error = False

        if (
            get_field(context, "argsComplete")
            and preview_input
            and not component.preview
            and not component.previewPending
        ):
            component.previewPending = True
            request_key = args_key

            async def preview_edits() -> None:
                request = await compute_edits_diff(
                    preview_input["path"],
                    preview_input["edits"],
                    get_field(context, "cwd"),
                )
                if component.previewArgsKey == request_key:
                    set_edit_preview(component, request, request_key)
                    get_field(context, "invalidate")()

            asyncio.ensure_future(preview_edits())

        return build_edit_call_component(
            component, args, theme, get_field(context, "cwd")
        )

    def render_result(
        result: dict[str, Any],
        _options: Any,
        theme: Theme,
        context: ToolRenderContext,
    ) -> Container:
        state = get_field(context, "state") or {}
        call_component = get_field(state, "call_component")
        context_args = get_field(context, "args")
        preview_input = get_renderable_preview_input(context_args)
        args_key = (
            json.dumps(
                {"path": preview_input["path"], "edits": preview_input["edits"]},
                default=str,
            )
            if preview_input
            else None
        )
        result_diff = (
            None
            if get_field(context, "isError")
            else get_field(get_field(result, "details"), "diff")
        )
        changed = False
        if call_component is not None:
            if isinstance(result_diff, str):
                changed = (
                    set_edit_preview(
                        call_component,
                        EditDiffResult(
                            diff=result_diff,
                            firstChangedLine=get_field(
                                get_field(result, "details"), "firstChangedLine"
                            ),
                        ),
                        args_key,
                    )
                    or changed
                )
            if call_component.settled_error != get_field(context, "isError"):
                call_component.settled_error = get_field(context, "isError")
                changed = True
            if changed:
                build_edit_call_component(
                    call_component, context_args, theme, get_field(context, "cwd")
                )

        output = format_edit_result(
            context_args,
            call_component.preview if call_component is not None else None,
            result,
            theme,
            get_field(context, "isError"),
        )
        component = get_field(context, "last_component")
        if not isinstance(component, Container):
            component = Container()
        component.clear()
        if not output:
            return component
        component.add_child(Spacer(1))
        component.add_child(Text(output, 1, 0))
        return component

    return {
        "name": "edit",
        "label": "edit",
        "description": (
            "Edit a single file using exact text replacement. Every edits[].oldText must match a unique, "
            "non-overlapping region of the original file. If two changes affect the same block or nearby "
            "lines, merge them into one edit instead of emitting overlapping edits. Do not include large "
            "unchanged regions just to connect distant changes."
        ),
        "promptSnippet": (
            "Make precise file edits with exact text replacement, including multiple disjoint edits in one call"
        ),
        "promptGuidelines": [
            "Use edit for precise changes (edits[].oldText must match exactly)",
            (
                "When changing multiple separate locations in one file, use one edit call with multiple entries in "
                "edits[] instead of multiple edit calls"
            ),
            (
                "Each edits[].oldText is matched against the original file, not after earlier edits are applied. "
                "Do not emit overlapping or nested edits. Merge nearby changes into one edit."
            ),
            (
                "Keep edits[].oldText as small as possible while still being unique in the file. Do not pad with "
                "large unchanged regions."
            ),
        ],
        "parameters": EDIT_SCHEMA,
        "renderShell": "self",
        "prepareArguments": prepare_edit_arguments,
        "execute": execute,
        "renderCall": render_call,
        "renderResult": render_result,
    }


def create_edit_tool(cwd: str, options: EditToolOptions | None = None) -> Any:
    return wrap_tool_definition(create_edit_tool_definition(cwd, options))

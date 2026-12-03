"""把会话记录导出为独立 HTML 文件。"""

import base64
import json
import math
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from agent.harness.session import SessionManager

from ...config import APP_NAME, get_export_template_dir
from ...modes.interactive.theme.theme import (
    get_resolved_theme_colors,
    get_theme_export_colors,
)
from ...utils.paths import normalize_path, resolve_path
from .tool_renderer import ToolHtmlRenderer

if TYPE_CHECKING:
    from agent.types import AgentState


class RenderedToolHtml(TypedDict, total=False):
    """Pre-rendered HTML for a custom tool call and result."""

    callHtml: str
    resultHtmlCollapsed: str
    resultHtmlExpanded: str


class ExportOptions(TypedDict, total=False):
    """Options for the HTML export functions."""

    outputPath: str | None
    themeName: str | None
    toolRenderer: ToolHtmlRenderer
    """Optional tool renderer for custom tools."""


_HEX_COLOR_REGEX = re.compile(r"^#([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})$")
_RGB_COLOR_REGEX = re.compile(r"^rgb\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)$")


def parse_color(color: str) -> dict[str, int] | None:
    """Parse a color string to RGB values. Supports hex (#RRGGBB) and rgb(r,g,b) formats."""
    hex_match = _HEX_COLOR_REGEX.match(color)
    if hex_match:
        return {
            "r": int(hex_match.group(1), 16),
            "g": int(hex_match.group(2), 16),
            "b": int(hex_match.group(3), 16),
        }
    rgb_match = _RGB_COLOR_REGEX.match(color)
    if rgb_match:
        return {
            "r": int(rgb_match.group(1), 10),
            "g": int(rgb_match.group(2), 10),
            "b": int(rgb_match.group(3), 10),
        }
    return None


def get_luminance(r: int, g: int, b: int) -> float:
    """Calculate relative luminance of a color (0-1, higher = lighter)."""

    def to_linear(c: int) -> float:
        s = c / 255
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * to_linear(r) + 0.7152 * to_linear(g) + 0.0722 * to_linear(b)


def _js_round(value: float) -> int:
    """``Math.round`` - always rounds a half up, unlike Python's banker's rounding."""
    return math.floor(value + 0.5)


def adjust_brightness(color: str, factor: float) -> str:
    """Adjust color brightness. Factor > 1 lightens, < 1 darkens."""
    parsed = parse_color(color)
    if not parsed:
        return color

    def adjust(c: int) -> int:
        return min(255, max(0, _js_round(c * factor)))

    return f"rgb({adjust(parsed['r'])}, {adjust(parsed['g'])}, {adjust(parsed['b'])})"


def derive_export_colors(base_color: str) -> dict[str, str]:
    """Derive export background colors from a base color (e.g., userMessageBg)."""
    parsed = parse_color(base_color)
    if not parsed:
        return {
            "pageBg": "rgb(24, 24, 30)",
            "cardBg": "rgb(30, 30, 36)",
            "infoBg": "rgb(60, 55, 40)",
        }

    luminance = get_luminance(parsed["r"], parsed["g"], parsed["b"])
    is_light = luminance > 0.5

    if is_light:
        return {
            "pageBg": adjust_brightness(base_color, 0.96),
            "cardBg": base_color,
            "infoBg": (
                f"rgb({min(255, parsed['r'] + 10)}, {min(255, parsed['g'] + 5)}, "
                f"{max(0, parsed['b'] - 20)})"
            ),
        }
    return {
        "pageBg": adjust_brightness(base_color, 0.7),
        "cardBg": adjust_brightness(base_color, 0.85),
        "infoBg": f"rgb({min(255, parsed['r'] + 20)}, {min(255, parsed['g'] + 15)}, {parsed['b']})",
    }


def generate_theme_vars(theme_name: str | None = None) -> str:
    """Generate CSS custom property declarations from theme colors."""
    colors = get_resolved_theme_colors(theme_name)
    lines: list[str] = []
    for key, value in colors.items():
        lines.append(f"--{key}: {value};")

    # Use explicit theme export colors if available, otherwise derive from userMessageBg
    theme_export = get_theme_export_colors(theme_name)
    user_message_bg = colors.get("userMessageBg") or "#343541"
    derived_colors = derive_export_colors(user_message_bg)

    lines.append(
        f"--exportPageBg: {_coalesce(theme_export.get('pageBg'), derived_colors['pageBg'])};"
    )
    lines.append(
        f"--exportCardBg: {_coalesce(theme_export.get('cardBg'), derived_colors['cardBg'])};"
    )
    lines.append(
        f"--exportInfoBg: {_coalesce(theme_export.get('infoBg'), derived_colors['infoBg'])};"
    )

    return "\n      ".join(lines)


def _coalesce(value: str | None, fallback: str) -> str:
    """``value ?? fallback`` - keep an explicitly set value, including an empty string."""
    return fallback if value is None else value


class SessionData(TypedDict, total=False):
    header: Any
    entries: list[Any]
    leafId: str | None
    systemPrompt: str
    tools: list[dict[str, Any]]
    renderedTools: dict[str, RenderedToolHtml]
    """Pre-rendered HTML for custom tool calls/results, keyed by tool call ID."""


def _read_template_file(template_dir: str, relative_path: str) -> str:
    """``readFileSync(path, "utf-8")``."""
    return (Path(template_dir) / relative_path).read_text(encoding="utf-8")


def _stringify_session_data(session_data: SessionData) -> str:
    """``JSON.stringify(sessionData)`` - no ASCII escaping and no added spaces."""
    return json.dumps(session_data, ensure_ascii=False, separators=(",", ":"))


def generate_html(session_data: SessionData, theme_name: str | None = None) -> str:
    """Core HTML generation logic shared by both export functions."""
    template_dir = get_export_template_dir()
    template = _read_template_file(template_dir, "template.html")
    template_css = _read_template_file(template_dir, "template.css")
    template_js = _read_template_file(template_dir, "template.js")
    marked_js = _read_template_file(
        template_dir, os.path.join("vendor", "marked.min.js")
    )
    hljs_js = _read_template_file(
        template_dir, os.path.join("vendor", "highlight.min.js")
    )

    theme_vars = generate_theme_vars(theme_name)
    colors = get_resolved_theme_colors(theme_name)
    theme_export = get_theme_export_colors(theme_name)
    derived_export_colors = derive_export_colors(
        colors.get("userMessageBg") or "#343541"
    )
    body_bg = _coalesce(theme_export.get("pageBg"), derived_export_colors["pageBg"])
    container_bg = _coalesce(
        theme_export.get("cardBg"), derived_export_colors["cardBg"]
    )
    info_bg = _coalesce(theme_export.get("infoBg"), derived_export_colors["infoBg"])

    # Base64 encode session data to avoid escaping issues
    session_data_base64 = base64.b64encode(
        _stringify_session_data(session_data).encode("utf-8")
    ).decode("utf-8")

    # Build the CSS with theme variables injected (``String.replace`` replaces the
    # first occurrence only, so keep the same single-replacement behavior).
    css = template_css.replace("{{THEME_VARS}}", theme_vars, 1)
    css = css.replace("{{BODY_BG}}", body_bg, 1)
    css = css.replace("{{CONTAINER_BG}}", container_bg, 1)
    css = css.replace("{{INFO_BG}}", info_bg, 1)

    rendered = template.replace("{{CSS}}", css, 1)
    rendered = rendered.replace("{{JS}}", template_js, 1)
    rendered = rendered.replace("{{SESSION_DATA}}", session_data_base64, 1)
    rendered = rendered.replace("{{MARKED_JS}}", marked_js, 1)
    return rendered.replace("{{HIGHLIGHT_JS}}", hljs_js, 1)


# Tools rendered directly by the HTML template (not pre-rendered via TUI->ANSI->HTML pipeline)
TEMPLATE_RENDERED_TOOLS = {"bash", "read", "write", "edit", "ls"}


def pre_render_custom_tools(
    entries: list[dict[str, Any]],
    tool_renderer: ToolHtmlRenderer,
) -> dict[str, RenderedToolHtml]:
    """Pre-render custom tools to HTML using their TUI renderers."""
    rendered_tools: dict[str, RenderedToolHtml] = {}

    for entry in entries:
        if entry.get("type") != "message":
            continue
        msg = entry.get("message") or {}

        # Find tool calls in assistant messages
        if msg.get("role") == "assistant" and isinstance(msg.get("content"), list):
            for block in msg["content"]:
                if (
                    block.get("type") == "toolCall"
                    and block.get("name") not in TEMPLATE_RENDERED_TOOLS
                ):
                    call_html = tool_renderer.renderCall(
                        block.get("id"), block.get("name"), block.get("arguments")
                    )
                    if call_html:
                        rendered_tools[block["id"]] = {"callHtml": call_html}

        # Find tool results
        if msg.get("role") == "toolResult" and msg.get("toolCallId"):
            tool_name = msg.get("toolName") or ""
            # Only render if we have a pre-rendered call OR it's not template-rendered
            existing = rendered_tools.get(msg["toolCallId"])
            if existing or tool_name not in TEMPLATE_RENDERED_TOOLS:
                rendered = tool_renderer.renderResult(
                    msg["toolCallId"],
                    tool_name,
                    msg.get("content") or [],
                    msg.get("details"),
                    msg.get("isError") or False,
                )
                if rendered is not None:
                    # ``{...existing, resultHtmlCollapsed, resultHtmlExpanded}`` - an
                    # undefined member is omitted, exactly as ``JSON.stringify`` does.
                    merged: RenderedToolHtml = {}
                    if existing:
                        merged.update(existing)
                    if rendered.get("collapsed") is not None:
                        merged["resultHtmlCollapsed"] = rendered["collapsed"]
                    if rendered.get("expanded") is not None:
                        merged["resultHtmlExpanded"] = rendered["expanded"]
                    rendered_tools[msg["toolCallId"]] = merged

    return rendered_tools


def _basename(file_path: str, ext: str) -> str:
    """``path.basename(filePath, ext)`` - strip ``ext`` only when it is the real suffix."""
    base = os.path.basename(file_path)
    if ext and base.endswith(ext):
        return base[: -len(ext)] if base != ext else ""
    return base


async def export_session_to_html(
    sm: SessionManager,
    state: AgentState | None = None,
    options: ExportOptions | str | None = None,
) -> str:
    """Export session to HTML using SessionManager and AgentState.

    Used by TUI's /export command.
    """
    opts: ExportOptions = (
        {"outputPath": options} if isinstance(options, str) else (options or {})
    )

    session_file = sm.get_session_file()
    if not session_file:
        raise RuntimeError("Cannot export in-memory session to HTML")
    if not os.path.exists(session_file):
        raise RuntimeError("Nothing to export yet - start a conversation first")

    entries = sm.get_entries()

    # Pre-render custom tools if a tool renderer is provided
    rendered_tools: dict[str, RenderedToolHtml] | None = None
    tool_renderer = opts.get("toolRenderer")
    if tool_renderer:
        rendered_tools = pre_render_custom_tools(entries, tool_renderer)
        # Only include if we actually rendered something
        if len(rendered_tools) == 0:
            rendered_tools = None

    session_data: SessionData = {
        "header": sm.get_header(),
        "entries": entries,
        "leafId": sm.get_leaf_id(),
    }
    if state is not None:
        # ``state?.systemPrompt`` / ``state?.tools?.map(...)`` are ``undefined``
        # when absent, which ``JSON.stringify`` omits from the payload.
        system_prompt = getattr(state, "system_prompt", None)
        if system_prompt is not None:
            session_data["systemPrompt"] = system_prompt
        tools = getattr(state, "tools", None)
        if tools is not None:
            session_data["tools"] = [
                {
                    key: value
                    for key, value in (
                        ("name", tool.name),
                        ("description", tool.description),
                        ("parameters", tool.parameters),
                    )
                    if value is not None
                }
                for tool in tools
            ]
    if rendered_tools is not None:
        session_data["renderedTools"] = rendered_tools

    html = generate_html(session_data, opts.get("themeName"))

    output_path_raw = opts.get("outputPath")
    output_path = normalize_path(output_path_raw) if output_path_raw else None
    if not output_path:
        session_basename = _basename(session_file, ".jsonl")
        output_path = f"{APP_NAME}-session-{session_basename}.html"

    Path(output_path).write_text(html, encoding="utf-8")
    return output_path


async def export_from_file(
    input_path: str, options: ExportOptions | str | None = None
) -> str:
    """Export session file to HTML (standalone, without AgentState).

    Used by CLI for exporting arbitrary session files.
    """
    opts: ExportOptions = (
        {"outputPath": options} if isinstance(options, str) else (options or {})
    )
    resolved_input_path = resolve_path(input_path)

    if not os.path.exists(resolved_input_path):
        raise RuntimeError(f"File not found: {resolved_input_path}")

    sm = SessionManager.open(resolved_input_path)

    session_data: SessionData = {
        "header": sm.get_header(),
        "entries": sm.get_entries(),
        "leafId": sm.get_leaf_id(),
    }

    html = generate_html(session_data, opts.get("themeName"))

    output_path_raw = opts.get("outputPath")
    output_path = normalize_path(output_path_raw) if output_path_raw else None
    if not output_path:
        input_basename = _basename(resolved_input_path, ".jsonl")
        output_path = f"{APP_NAME}-session-{input_basename}.html"

    Path(output_path).write_text(html, encoding="utf-8")
    return output_path


__all__ = [
    "TEMPLATE_RENDERED_TOOLS",
    "ExportOptions",
    "RenderedToolHtml",
    "SessionData",
    "ToolHtmlRenderer",
    "adjust_brightness",
    "derive_export_colors",
    "export_from_file",
    "export_session_to_html",
    "generate_html",
    "generate_theme_vars",
    "get_luminance",
    "parse_color",
    "pre_render_custom_tools",
]

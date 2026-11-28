"""把扩展工具的自定义渲染结果转换为 HTML。"""

import re
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Protocol, TypedDict

from .ansi_to_html import ansi_lines_to_html

if TYPE_CHECKING:
    from ...modes.interactive.theme.theme import Theme
    from ..extensions.types import ToolDefinition, ToolRenderContext


class ToolHtmlRendererDeps(TypedDict, total=False):
    """Dependencies for :func:`create_tool_html_renderer`."""

    getToolDefinition: Callable[[str], ToolDefinition | None]
    """Function to look up tool definition by name."""

    theme: Theme
    """Theme for styling."""

    cwd: str
    """Working directory for render context."""

    width: int
    """Terminal width for rendering (default: 100)."""


class ToolHtmlRenderer(Protocol):
    """Render custom tools to HTML. Used by agent-session to pre-render extension tool output."""

    def renderCall(self, tool_call_id: str, tool_name: str, args: Any) -> str | None:  # noqa: N802 - 工具渲染器协议方法
        """Render a tool call to HTML. Returns None if tool has no custom renderer."""
        ...

    def renderResult(  # noqa: N802 - 工具渲染器协议方法
        self,
        tool_call_id: str,
        tool_name: str,
        result: list[dict[str, Any]],
        details: Any,
        is_error: bool,
    ) -> dict[str, str] | None:
        """Render a tool result to collapsed/expanded HTML. Returns None if tool has no custom renderer."""
        ...


ANSI_ESCAPE_REGEX = re.compile(r"\x1b\[[\d;]*m")


def is_blank_rendered_line(line: str) -> bool:
    return ANSI_ESCAPE_REGEX.sub("", line).strip() == ""


def trim_rendered_result_lines(lines: list[str]) -> list[str]:
    start = 0
    end = len(lines)
    while start < end and is_blank_rendered_line(lines[start]):
        start += 1
    while end > start and is_blank_rendered_line(lines[end - 1]):
        end -= 1
    return lines[start:end]


def _get_dep(deps: Any, key: str) -> Any:
    """Read a dependency field from a dict-shaped or attribute-shaped ``deps``."""
    if isinstance(deps, Mapping):
        return deps.get(key)
    return getattr(deps, key, None)


def _get_field(value: Any, key: str) -> Any:
    """从 dict 或带属性的对象读取字段。"""
    if isinstance(value, Mapping):
        return value.get(key)
    return getattr(value, key, None)


class _ToolHtmlRenderer:
    """Implementation of :class:`ToolHtmlRenderer` returned by :func:`create_tool_html_renderer`."""

    def __init__(
        self,
        get_tool_definition: Callable[[str], Any],
        theme: Any,
        cwd: str,
        width: int,
    ) -> None:
        self._getToolDefinition = get_tool_definition
        self._theme = theme
        self._cwd = cwd
        self._width = width
        self._renderedCallComponents: dict[str, Any] = {}
        self._renderedResultComponents: dict[str, Any] = {}
        self._renderedStates: dict[str, Any] = {}
        self._renderedArgs: dict[str, Any] = {}

    def _get_state(self, tool_call_id: str) -> Any:
        state = self._renderedStates.get(tool_call_id)
        if not state:
            state = {}
            self._renderedStates[tool_call_id] = state
        return state

    def _create_render_context(
        self,
        tool_call_id: str,
        last_component: Any,
        expanded: bool,
        is_partial: bool,
        is_error: bool,
    ) -> ToolRenderContext:
        return {
            "args": self._renderedArgs.get(tool_call_id),
            "toolCallId": tool_call_id,
            "invalidate": lambda: None,
            "lastComponent": last_component,
            "state": self._get_state(tool_call_id),
            "cwd": self._cwd,
            "executionStarted": True,
            "argsComplete": True,
            "isPartial": is_partial,
            "expanded": expanded,
            "showImages": False,
            "isError": is_error,
        }

    def renderCall(self, tool_call_id: str, tool_name: str, args: Any) -> str | None:  # noqa: N802 - 工具渲染器协议方法
        try:
            self._renderedArgs[tool_call_id] = args
            tool_def = self._getToolDefinition(tool_name)
            renderCall = _get_field(tool_def, "renderCall")  # noqa: N806 - 工具渲染器协议方法
            if renderCall is None:
                return None

            component = renderCall(
                args,
                self._theme,
                self._create_render_context(
                    tool_call_id,
                    self._renderedCallComponents.get(tool_call_id),
                    False,
                    True,
                    False,
                ),
            )
            self._renderedCallComponents[tool_call_id] = component
            lines = component.render(self._width)
            return ansi_lines_to_html(lines)
        except Exception:  # noqa: BLE001 - 渲染失败时回退到结构化输出
            # On error, return None so HTML export can fall back to structured result rendering
            return None

    def renderResult(  # noqa: N802 - 工具渲染器协议方法
        self,
        tool_call_id: str,
        tool_name: str,
        result: list[dict[str, Any]],
        details: Any,
        is_error: bool,
    ) -> dict[str, str] | None:
        try:
            tool_def = self._getToolDefinition(tool_name)
            renderResult = _get_field(tool_def, "renderResult")  # noqa: N806 - 工具渲染器协议方法
            if renderResult is None:
                return None

            # Build AgentToolResult from content array
            # Cast content since session storage uses generic object types
            agent_tool_result = {
                "content": result,
                "details": details,
                "isError": is_error,
            }

            # Render collapsed
            collapsed_component = renderResult(
                agent_tool_result,
                {"expanded": False, "isPartial": False},
                self._theme,
                self._create_render_context(
                    tool_call_id,
                    self._renderedResultComponents.get(tool_call_id),
                    False,
                    False,
                    is_error,
                ),
            )
            self._renderedResultComponents[tool_call_id] = collapsed_component
            collapsed = ansi_lines_to_html(
                trim_rendered_result_lines(collapsed_component.render(self._width))
            )

            # Render expanded
            expanded_component = renderResult(
                agent_tool_result,
                {"expanded": True, "isPartial": False},
                self._theme,
                self._create_render_context(
                    tool_call_id,
                    self._renderedResultComponents.get(tool_call_id),
                    True,
                    False,
                    is_error,
                ),
            )
            self._renderedResultComponents[tool_call_id] = expanded_component
            expanded = ansi_lines_to_html(
                trim_rendered_result_lines(expanded_component.render(self._width))
            )

            rendered: dict[str, str] = {}
            if collapsed and collapsed != expanded:
                rendered["collapsed"] = collapsed
            rendered["expanded"] = expanded
            return rendered
        except Exception:  # noqa: BLE001 - 渲染失败时回退到结构化输出
            # On error, return None so HTML export can fall back to structured result rendering
            return None


def create_tool_html_renderer(deps: ToolHtmlRendererDeps) -> ToolHtmlRenderer:
    """Create a tool HTML renderer.

    The renderer looks up tool definitions and invokes their renderCall/renderResult
    methods, converting the resulting TUI Component output (ANSI) to HTML.
    """
    get_tool_definition = _get_dep(deps, "getToolDefinition")
    theme = _get_dep(deps, "theme")
    cwd = _get_dep(deps, "cwd")
    width = _get_dep(deps, "width")
    if width is None:
        width = 100

    return _ToolHtmlRenderer(get_tool_definition, theme, cwd, width)

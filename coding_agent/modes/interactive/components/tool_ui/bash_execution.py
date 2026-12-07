"""bash 命令执行输出组件。"""

import re
from typing import TYPE_CHECKING, Any, Literal

from coding_agent.core.tools.support.truncate import (
    DEFAULT_MAX_BYTES,
    DEFAULT_MAX_LINES,
    truncate_tail,
)
from coding_agent.keybinding_hints import expand_hint, key_text
from coding_agent.theme import theme
from coding_agent.utils.text import strip_ansi
from coding_agent.utils.visual_truncate import truncate_to_visual_lines
from ui.tui import Container, Loader, Spacer, Text

from ..layout.dynamic_border import DynamicBorder

if TYPE_CHECKING:
    from ui.tui import TUI

# Preview line limit when not expanded (matches tool execution behavior)
PREVIEW_LINES = 20

_CRLF_RE = re.compile(r"\r\n")
_CR_RE = re.compile(r"\r")


class _PreviewLinesComponent:
    """Cached ``truncate_to_visual_lines`` wrapper used as a child component."""

    def __init__(self, styled_input: str, max_lines: int, padding_x: int) -> None:
        self._styledInput = styled_input
        self._maxLines = max_lines
        self._paddingX = padding_x
        self._cachedWidth: int | None = None
        self._cachedLines: list[str] | None = None

    def render(self, width: int) -> list[str]:
        if self._cachedLines is None or self._cachedWidth != width:
            result = truncate_to_visual_lines(
                self._styledInput, self._maxLines, width, self._paddingX
            )
            self._cachedLines = result["visualLines"]
            self._cachedWidth = width
        return self._cachedLines or []

    def invalidate(self) -> None:
        self._cachedWidth = None
        self._cachedLines = None


class BashExecutionComponent(Container):
    """展示 bash 命令及其流式输出。"""

    def __init__(
        self, command: str, ui: TUI, exclude_from_context: bool = False
    ) -> None:
        super().__init__()
        self.command = command
        self.outputLines: list[str] = []
        self.status: Literal["running", "complete", "cancelled", "error"] = "running"
        self.exit_code: int | None = None
        self.truncation_result: dict[str, Any] | None = None
        self.full_output_path: str | None = None
        self.expanded = False

        # Use dim border for excluded-from-context commands (!! prefix)
        color_key = "dim" if exclude_from_context else "bashMode"

        # Add spacer
        self.add_child(Spacer(1))

        # Top border
        def border_color(string: str) -> str:
            return theme.fg(color_key, string)

        self.add_child(DynamicBorder(border_color))

        # Content container (holds dynamic content between borders)
        self.contentContainer = Container()
        self.add_child(self.contentContainer)

        # Command header
        header = Text(theme.fg(color_key, theme.bold(f"$ {command}")), 1, 0)
        self.contentContainer.add_child(header)

        # Loader
        self.loader = Loader(
            ui,
            lambda spinner: theme.fg(color_key, spinner),
            lambda text: theme.fg("muted", text),
            f"Running... ({key_text('tui.select.cancel')} to cancel)",  # Plain text for loader
        )
        self.contentContainer.add_child(self.loader)

        # Bottom border
        self.add_child(DynamicBorder(border_color))

    def set_expanded(self, expanded: bool) -> None:
        """设置展开（完整输出）或折叠（预览）。"""
        self.expanded = expanded
        self.update_display()

    def handle_click(self, _x: int, _y: int, _width: int) -> bool:
        """Toggle preview/full output when the block is double-clicked."""
        self.set_expanded(not self.expanded)
        return True

    def invalidate(self) -> None:
        """失效缓存并重绘。"""
        super().invalidate()
        self.update_display()

    def append_output(self, chunk: str) -> None:
        """追加一块流式输出并重绘。"""
        # Strip ANSI codes and normalize line endings
        # Note: binary data is already sanitized by the bash renderer.
        clean = _CR_RE.sub("\n", _CRLF_RE.sub("\n", strip_ansi(chunk)))

        # Append to output lines
        new_lines = clean.split("\n")
        if len(self.outputLines) > 0 and len(new_lines) > 0:
            # Append first chunk to last line (incomplete line continuation)
            self.outputLines[-1] += new_lines[0]
            self.outputLines.extend(new_lines[1:])
        else:
            self.outputLines.extend(new_lines)

        self.update_display()

    def set_complete(
        self,
        exit_code: int | None,
        cancelled: bool,
        truncation_result: dict[str, Any] | None = None,
        full_output_path: str | None = None,
    ) -> None:
        self.exit_code = exit_code
        self.status = (
            "cancelled"
            if cancelled
            else ("error" if exit_code not in (0, None) else "complete")
        )
        self.truncation_result = truncation_result
        self.full_output_path = full_output_path

        # Stop loader
        self.loader.stop()

        self.update_display()

    def update_display(self) -> None:
        """按展开状态与截断限制重建内容。"""
        # Apply truncation for LLM context limits (same limits as bash tool)
        full_output = "\n".join(self.outputLines)
        context_truncation = truncate_tail(
            full_output,
            {"maxLines": DEFAULT_MAX_LINES, "maxBytes": DEFAULT_MAX_BYTES},
        )

        # Get the lines to potentially display (after context truncation)
        context_content = context_truncation.get("content")
        available_lines = context_content.split("\n") if context_content else []

        # Apply preview truncation based on expanded state
        preview_logical_lines = available_lines[-PREVIEW_LINES:]
        hidden_line_count = len(available_lines) - len(preview_logical_lines)

        # Rebuild content container
        self.contentContainer.clear()

        # Command header
        header = Text(theme.fg("bashMode", theme.bold(f"$ {self.command}")), 1, 0)
        self.contentContainer.add_child(header)

        # Output
        if len(available_lines) > 0:
            if self.expanded:
                # Show all lines
                display_text = "\n".join(
                    theme.fg("muted", line) for line in available_lines
                )
                self.contentContainer.add_child(Text(f"\n{display_text}", 1, 0))
            else:
                # Use shared visual truncation utility with width-aware caching
                styled_output = "\n".join(
                    theme.fg("muted", line) for line in preview_logical_lines
                )
                styled_input = f"\n{styled_output}"
                self.contentContainer.add_child(
                    _PreviewLinesComponent(styled_input, PREVIEW_LINES, 1)
                )

        # Loader or status
        if self.status == "running":
            self.contentContainer.add_child(self.loader)
        else:
            status_parts: list[str] = []

            # Show how many lines are hidden (collapsed preview)
            if hidden_line_count > 0:
                if self.expanded:
                    status_parts.append(
                        f"{theme.fg('muted', '(')}{expand_hint('to collapse')}{theme.fg('muted', ')')}"
                    )
                else:
                    status_parts.append(
                        f"{theme.fg('muted', f'... {hidden_line_count} more lines (')}"
                        f"{expand_hint('to expand')}{theme.fg('muted', ')')}"
                    )

            if self.status == "cancelled":
                status_parts.append(theme.fg("warning", "(cancelled)"))
            elif self.status == "error":
                status_parts.append(theme.fg("error", f"(exit {self.exit_code})"))

            # Add truncation warning (context truncation, not preview truncation)
            was_truncated = (self.truncation_result or {}).get(
                "truncated"
            ) or context_truncation.get("truncated")
            if was_truncated and self.full_output_path:
                status_parts.append(
                    theme.fg(
                        "warning",
                        f"Output truncated. Full output: {self.full_output_path}",
                    )
                )

            if len(status_parts) > 0:
                self.contentContainer.add_child(
                    Text("\n" + "\n".join(status_parts), 1, 0)
                )

    def get_output(self) -> str:
        """返回用于构造 ``BashExecutionMessage`` 的原始输出。"""
        return "\n".join(self.outputLines)

    def get_command(self) -> str:
        """返回执行的命令。"""
        return self.command

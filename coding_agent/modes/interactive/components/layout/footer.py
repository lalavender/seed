"""交互模式底部状态栏。"""

import os
import re
from typing import TYPE_CHECKING, Any

from coding_agent.env import experimental_features_enabled
from coding_agent.modes.interactive.theme.theme import theme
from ui.tui import Component, truncate_to_width, visible_width

if TYPE_CHECKING:
    from coding_agent.core.agent_session import AgentSession
    from coding_agent.core.workspace import ReadonlyFooterDataProvider

_STATUS_WHITESPACE_RE = re.compile(r"[\r\n\t]")
_MULTI_SPACE_RE = re.compile(r" +")


def sanitize_status_text(text: str) -> str:
    """Sanitize text for display in a single-line status.

    Removes newlines, tabs, carriage returns, and other control characters.
    """
    # Replace newlines, tabs, carriage returns with space, then collapse multiple spaces
    return _MULTI_SPACE_RE.sub(" ", _STATUS_WHITESPACE_RE.sub(" ", text)).strip()


def format_tokens(count: int) -> str:
    """Format token counts for compact footer display."""
    if count < 1000:
        return str(count)
    if count < 10000:
        return f"{count / 1000:.1f}k"
    if count < 1000000:
        return f"{round(count / 1000)}k"
    if count < 10000000:
        return f"{count / 1000000:.1f}M"
    return f"{round(count / 1000000)}M"


def format_cwd_for_footer(cwd: str, home: str | None) -> str:
    """把 home 目录前缀替换为 ``~``。"""
    if not home:
        return cwd

    resolved_cwd = os.path.abspath(cwd)
    resolved_home = os.path.abspath(home)
    relative_to_home = os.path.relpath(resolved_cwd, resolved_home)
    is_inside_home = relative_to_home == "" or (
        relative_to_home != ".."
        and not relative_to_home.startswith(f"..{os.sep}")
        and not os.path.isabs(relative_to_home)
    )

    if not is_inside_home:
        return cwd
    return "~" if relative_to_home == "" else f"~{os.sep}{relative_to_home}"


class FooterComponent(Component):
    """显示工作目录、token 统计与上下文使用量。

    统计从会话记录计算，git 分支与扩展状态由 provider 提供。
    """

    def __init__(
        self, session: AgentSession, footer_data: ReadonlyFooterDataProvider
    ) -> None:
        self._state: dict[str, Any] = {
            "auto_compact_enabled": True,
            "session": session,
        }
        self.footer_data = footer_data

    def set_session(self, session: AgentSession) -> None:
        """切换底部栏绑定的会话。"""
        self._state["session"] = session

    def set_auto_compact_enabled(self, enabled: bool) -> None:
        """设置是否显示自动压缩标记。"""
        self._state["auto_compact_enabled"] = enabled

    def invalidate(self) -> None:
        """空操作：git 分支缓存已由 provider 处理，保留以兼容调用点。"""

    def dispose(self) -> None:
        """空操作：git watcher 清理已由 provider 处理。"""

    def render(self, width: int) -> list[str]:
        """渲染目录、统计、模型与扩展状态行。"""
        state = self._state["session"].state

        # Calculate cumulative usage from ALL session entries (not just
        # post-compaction messages)
        total_input = 0
        total_output = 0
        total_cache_read = 0
        total_cache_write = 0
        total_cost = 0.0
        latest_cache_hit_rate: float | None = None

        for entry in self._state["session"].sessionManager.get_entries():
            if (
                entry.get("type") == "message"
                and (entry.get("message") or {}).get("role") == "assistant"
            ):
                usage = entry["message"].get("usage") or {}
                total_input += usage.get("input") or 0
                total_output += usage.get("output") or 0
                total_cache_read += usage.get("cacheRead") or 0
                total_cache_write += usage.get("cacheWrite") or 0
                total_cost += (usage.get("cost") or {}).get("total") or 0

                latest_prompt_tokens = (
                    (usage.get("input") or 0)
                    + (usage.get("cacheRead") or 0)
                    + (usage.get("cacheWrite") or 0)
                )
                latest_cache_hit_rate = (
                    ((usage.get("cacheRead") or 0) / latest_prompt_tokens) * 100
                    if latest_prompt_tokens > 0
                    else None
                )

        # Calculate context usage from session (handles compaction correctly).
        # After compaction, tokens are unknown until the next LLM response.
        context_usage = self._state["session"].getContextUsage()
        model = state.model
        if context_usage is not None and context_usage.get("contextWindow") is not None:
            context_window = context_usage["contextWindow"]
        elif model is not None and model.get("contextWindow") is not None:
            context_window = model["contextWindow"]
        else:
            context_window = 0

        # ``contextUsage?.percent !== null``: a missing usage object (undefined upstream)
        # formats as 0.0, while an explicit null (unknown after compaction) shows "?".
        if context_usage is None:
            context_percent_value = 0.0
            context_percent = "0.0"
        else:
            percent = context_usage.get("percent")
            context_percent_value = 0.0 if percent is None else percent
            context_percent = "?" if percent is None else f"{percent:.1f}"

        # Replace home directory with ~
        pwd = format_cwd_for_footer(
            self._state["session"].sessionManager.get_cwd(),
            os.environ.get("HOME") or os.environ.get("USERPROFILE"),
        )

        # Add git branch if available
        branch = self.footer_data.getGitBranch()
        if branch:
            pwd = f"{pwd} ({branch})"

        # Add session name if set
        session_name = self._state["session"].sessionManager.get_session_name()
        if session_name:
            pwd = f"{pwd} • {session_name}"

        # Build stats line
        stats_parts: list[str] = []
        if total_input:
            stats_parts.append(f"↑{format_tokens(total_input)}")
        if total_output:
            stats_parts.append(f"↓{format_tokens(total_output)}")
        if total_cache_read:
            stats_parts.append(f"R{format_tokens(total_cache_read)}")
        if total_cache_write:
            stats_parts.append(f"W{format_tokens(total_cache_write)}")
        if (
            total_cache_read > 0 or total_cache_write > 0
        ) and latest_cache_hit_rate is not None:
            stats_parts.append(f"CH{latest_cache_hit_rate:.1f}%")

        # Show cost with "(sub)" indicator if using OAuth subscription
        using_subscription = (
            self._state["session"].modelRegistry.is_using_o_auth(model)
            if model is not None
            else False
        )
        if total_cost or using_subscription:
            cost_str = f"${total_cost:.3f}{' (sub)' if using_subscription else ''}"
            stats_parts.append(cost_str)

        # Colorize context percentage based on usage
        auto_indicator = " (auto)" if self._state["auto_compact_enabled"] else ""
        context_percent_display = (
            f"?/{format_tokens(context_window)}{auto_indicator}"
            if context_percent == "?"
            else f"{context_percent}%/{format_tokens(context_window)}{auto_indicator}"
        )
        if context_percent_value > 90:
            context_percent_str = theme.fg("error", context_percent_display)
        elif context_percent_value > 70:
            context_percent_str = theme.fg("warning", context_percent_display)
        else:
            context_percent_str = context_percent_display
        stats_parts.append(context_percent_str)
        if experimental_features_enabled():
            stats_parts.append(
                f"{theme.fg('dim', '•')} {theme.bold(theme.fg('warning', 'xp'))}"
            )

        stats_left = " ".join(stats_parts)

        # Add model name on the right side, plus thinking level if model supports it
        model_name = model.get("id") if model is not None else None
        model_name = model_name or "no-model"

        stats_left_width = visible_width(stats_left)

        # If statsLeft is too wide, truncate it
        if stats_left_width > width:
            stats_left = truncate_to_width(stats_left, width, "...")
            stats_left_width = visible_width(stats_left)

        # Calculate available space for padding (minimum 2 spaces between stats and model)
        min_padding = 2

        # Add thinking level indicator if model supports reasoning
        right_side_without_provider = model_name
        if model is not None and model.get("reasoning"):
            thinking_level = state.thinking_level or "off"
            right_side_without_provider = (
                f"{model_name} • thinking off"
                if thinking_level == "off"
                else f"{model_name} • {thinking_level}"
            )

        # Prepend the provider in parentheses if there are multiple providers and
        # there's enough room
        right_side = right_side_without_provider
        if self.footer_data.getAvailableProviderCount() > 1 and model is not None:
            right_side = f"({model.get('provider')}) {right_side_without_provider}"
            if stats_left_width + min_padding + visible_width(right_side) > width:
                # Too wide, fall back
                right_side = right_side_without_provider

        right_side_width = visible_width(right_side)
        total_needed = stats_left_width + min_padding + right_side_width

        if total_needed <= width:
            # Both fit - add padding to right-align model
            padding = " " * (width - stats_left_width - right_side_width)
            stats_line = stats_left + padding + right_side
        else:
            # Need to truncate right side
            available_for_right = width - stats_left_width - min_padding
            if available_for_right > 0:
                truncated_right = truncate_to_width(right_side, available_for_right, "")
                truncated_right_width = visible_width(truncated_right)
                padding = " " * max(0, width - stats_left_width - truncated_right_width)
                stats_line = stats_left + padding + truncated_right
            else:
                # Not enough space for right side at all
                stats_line = stats_left

        # Apply dim to each part separately. statsLeft may contain color codes (for
        # context %) that end with a reset, which would clear an outer dim wrapper.
        # So we dim the parts before and after the colored section independently.
        dim_stats_left = theme.fg("dim", stats_left)
        remainder = stats_line[len(stats_left) :]  # padding + rightSide
        dim_remainder = theme.fg("dim", remainder)

        pwd_line = truncate_to_width(
            theme.fg("dim", pwd), width, theme.fg("dim", "...")
        )
        lines = [pwd_line, dim_stats_left + dim_remainder]

        # Add extension statuses on a single line, sorted by key alphabetically
        extension_statuses = self.footer_data.getExtensionStatuses()
        if len(extension_statuses) > 0:
            sorted_statuses = [
                sanitize_status_text(text)
                for _, text in sorted(
                    extension_statuses.items(),
                    key=lambda item: item[0],
                )
            ]
            status_line = " ".join(sorted_statuses)
            # Truncate to terminal width with dim ellipsis for consistency with footer style
            lines.append(truncate_to_width(status_line, width, theme.fg("dim", "...")))

        return lines

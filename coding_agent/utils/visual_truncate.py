"""按可视行数截断文本。"""

from typing import TypedDict

from ui.tui import Text


class VisualTruncateResult(TypedDict):
    """``truncate_to_visual_lines`` 的结果。"""

    visualLines: list[str]
    """要显示的可视行。"""

    skipped_count: int
    """被隐藏的可视行数。"""


def truncate_to_visual_lines(
    text: str,
    max_visual_lines: int,
    width: int,
    padding_x: int = 0,
) -> VisualTruncateResult:
    """从末尾截断文本，最多保留 ``maxVisualLines`` 个可视行。

    行数按终端宽度换行后的结果计算。``padding_x`` 是 :class:`Text` 组件的水平
    内边距：结果放入自带内边距的 ``Box`` 时用 0，放入普通 ``Container`` 时用 1。
    """
    if not text:
        return VisualTruncateResult(visualLines=[], skipped_count=0)

    # Create a temporary Text component to render and get visual lines
    temp_text = Text(text, padding_x, 0)
    all_visual_lines = temp_text.render(width)

    if len(all_visual_lines) <= max_visual_lines:
        return VisualTruncateResult(visualLines=all_visual_lines, skipped_count=0)

    # Take the last N visual lines
    truncated_lines = all_visual_lines[-max_visual_lines:]
    skipped_count = len(all_visual_lines) - max_visual_lines

    return VisualTruncateResult(
        visualLines=truncated_lines, skipped_count=skipped_count
    )

"""工具渲染使用的文本、路径与字段读取辅助函数。"""

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ui.tui import get_capabilities, get_image_dimensions, hyperlink, image_fallback

from ...utils.ansi import strip_ansi
from ...utils.paths import resolve_path
from ...utils.shell import sanitize_binary_output

if TYPE_CHECKING:
    from coding_agent.modes.interactive.theme.theme import Theme

_TAB_RE = re.compile("\t")
_CR_RE = re.compile("\r")


def shorten_path(path: str) -> str:
    """把 home 目录前缀替换为 ``~``。"""
    home = os.path.expanduser("~")
    if path.startswith(home):
        return f"~{path[len(home) :]}"
    return path


def link_path(styled_text: str, raw_path: str, cwd: str) -> str:
    """支持超链接时把路径包装为指向绝对路径的链接。"""
    if not get_capabilities().hyperlinks:
        return styled_text
    absolute_path = resolve_path(raw_path, cwd)
    return hyperlink(styled_text, Path(absolute_path).as_uri())


def get_field(obj: Any, name: str, default: Any = None) -> Any:
    """从映射或属性式对象读取字段；``None`` 或缺失时返回 ``default``。"""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def coerce_str(value: Any) -> str | None:
    """把工具参数转成字符串：字符串原样返回，``None`` 转成空串，其他类型返回 ``None``。"""
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return None


def replace_tabs(text: str) -> str:
    """把制表符替换为三个空格。"""
    return _TAB_RE.sub("   ", text)


def normalize_display_text(text: str) -> str:
    """移除展示文本中的回车符。"""
    return _CR_RE.sub("", text)


def get_text_output(result: dict[str, Any] | None, show_images: bool) -> str:
    """拼接文本块；无法显示图片时追加图片占位提示。"""
    if not result:
        return ""

    blocks = result.get("content") or []
    text_blocks = [block for block in blocks if block.get("type") == "text"]
    image_blocks = [block for block in blocks if block.get("type") == "image"]

    output = "\n".join(
        sanitize_binary_output(strip_ansi(block.get("text") or "")).replace("\r", "")
        for block in text_blocks
    )

    caps = get_capabilities()
    if image_blocks and (not caps.images or not show_images):
        image_indicators = "\n".join(
            image_fallback(
                image.get("mimeType") or "image/unknown",
                (
                    get_image_dimensions(image["data"], image["mimeType"])
                    if image.get("data") and image.get("mimeType")
                    else None
                )
                or None,
            )
            for image in image_blocks
        )
        output = f"{output}\n{image_indicators}" if output else image_indicators

    return output


def invalid_arg_text(theme: Theme) -> str:
    """返回无效参数提示的样式化文本。"""
    return theme.fg("error", "[invalid arg]")


def render_tool_path(
    raw_path: str | None,
    theme: Theme,
    cwd: str,
    options: dict[str, Any] | None = None,
) -> str:
    """渲染工具调用中的路径参数，处理缺失与空值。"""
    if raw_path is None:
        return invalid_arg_text(theme)
    value = raw_path or (options or {}).get("emptyFallback")
    if not value:
        return theme.fg("toolOutput", "...")
    return link_path(theme.fg("accent", shorten_path(value)), value, cwd)

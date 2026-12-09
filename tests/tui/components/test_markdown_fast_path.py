"""纯文本单段快路径必须与全量 Markdown 渲染逐行一致。"""

from unittest.mock import patch

from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from ui.tui.components.markdown import (
    DefaultTextStyle,
    Markdown,
    MarkdownTheme,
    _is_plain_paragraph,
    _is_plain_suffix_safe,
)

NOOP_THEME = MarkdownTheme(
    heading=lambda text: text,
    link=lambda text: text,
    link_url=lambda text: text,
    code=lambda text: text,
    code_block=lambda text: text,
    code_block_border=lambda text: text,
    quote=lambda text: text,
    quote_border=lambda text: text,
    hr=lambda text: text,
    list_bullet=lambda text: text,
    bold=lambda text: text,
    italic=lambda text: text,
    strikethrough=lambda text: text,
    underline=lambda text: text,
)

COLOR = DefaultTextStyle(color=lambda text: f"\x1b[31m{text}\x1b[39m")
BACKGROUND = DefaultTextStyle(bg_color=lambda text: f"\x1b[44m{text}\x1b[49m")


def _full_render(
    text: str,
    width: int,
    padding_x: int,
    style: DefaultTextStyle | None,
) -> list[str]:
    """强制关闭快路径，用原 Markdown 解析/渲染作为参照。"""
    with patch("ui.tui.components.markdown._is_plain_paragraph", return_value=False):
        return Markdown(text, padding_x, 0, NOOP_THEME, style).render(width)


@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
@given(
    text=st.text(
        alphabet="abc XYZ 0123,;!?()[]{}。，、！？：；（）中文测试éñ—…《》",
        min_size=1,
        max_size=80,
    ),
    width=st.sampled_from([1, 2, 5, 10, 20, 80]),
    padding_x=st.integers(min_value=0, max_value=2),
    style=st.sampled_from([None, COLOR, BACKGROUND]),
)
def test_plain_fast_path_matches_full_render(
    text: str,
    width: int,
    padding_x: int,
    style: DefaultTextStyle | None,
) -> None:
    """每个前缀、每个宽度下，快路径输出必须等于全量渲染。"""
    assume(_is_plain_paragraph(text))
    incremental = Markdown("", padding_x, 0, NOOP_THEME, style)
    step = 1 if len(text) <= 20 else 3
    for end in range(1, len(text) + 1, step):
        prefix = text[:end]
        incremental.set_text(prefix)
        assert incremental.render(width) == _full_render(
            prefix, width, padding_x, style
        ), (prefix, width, padding_x, style)
    incremental.set_text(text)
    assert incremental.render(width) == _full_render(text, width, padding_x, style)


@settings(max_examples=30, deadline=None)
@given(
    first=st.text(alphabet="abc XYZ 0123", min_size=1, max_size=50),
    second=st.text(alphabet="abc XYZ 0123", min_size=1, max_size=50),
    width=st.sampled_from([5, 20, 80]),
)
def test_plain_fast_path_resets_on_non_append_update(
    first: str, second: str, width: int
) -> None:
    """非追加更新和宽度变化不能复用旧行。"""
    assume(_is_plain_paragraph(first))
    assume(_is_plain_paragraph(second))
    component = Markdown(first, 0, 0, NOOP_THEME)
    component.render(width)
    component.set_text(second)
    assert component.render(width) == _full_render(second, width, 0, None)
    component.set_text(first)
    assert component.render(width + 1) == _full_render(first, width + 1, 0, None)


BLOCK_PARTS = [
    "alpha beta",
    "second line with `code`",
    "- one\n- two",
    "1. first\n2. second",
    "> quote\n> second",
    "```py\nx = 1\n```",
    "| a | b |\n|---|---|\n| 1 | 2 |",
    "## heading",
    "text with [link](https://example.com)",
]


@settings(max_examples=20, deadline=None)
@given(
    parts=st.lists(st.sampled_from(BLOCK_PARTS), min_size=1, max_size=6),
    width=st.sampled_from([20, 40, 80]),
)
def test_incremental_scanner_matches_full_render(parts: list[str], width: int) -> None:
    doc = "\n\n".join(parts) + "\n\n"
    incremental = Markdown("", 0, 0, NOOP_THEME)
    step = 1 if len(doc) <= 120 else 5
    for end in range(1, len(doc) + 1, step):
        prefix = doc[:end]
        incremental.set_text(prefix)
        with patch(
            "ui.tui.components.markdown._IncrementalScanner.scan",
            return_value=(0, False),
        ):
            expected = Markdown(prefix, 0, 0, NOOP_THEME).render(width)
        assert incremental.render(width) == expected, (prefix, width)


def test_plain_suffix_rejects_autolink_spanning_append() -> None:
    assert not _is_plain_suffix_safe("example", ".com")
    assert not _is_plain_suffix_safe("user@example", ".com")
    assert _is_plain_suffix_safe("hello", " world")


def test_plain_fast_path_falls_back_when_autolink_spans_append() -> None:
    component = Markdown("example", 0, 0, NOOP_THEME)
    component.render(80)
    component.set_text("example.com")
    assert component.render(80) == _full_render("example.com", 80, 0, None)


STYLED = [
    DefaultTextStyle(color=lambda text: f"\x1b[31m{text}\x1b[39m"),
    DefaultTextStyle(bold=True),
    DefaultTextStyle(italic=True),
    DefaultTextStyle(underline=True),
    DefaultTextStyle(
        color=lambda text: f"\x1b[31m{text}\x1b[39m",
        bold=True,
        italic=True,
    ),
]


@settings(max_examples=30, deadline=None)
@given(
    text=st.text(
        alphabet="abc XYZ 0123,;!?()[]{}。，、！？：；（）中文测试éñ—…",
        min_size=1,
        max_size=60,
    ),
    width=st.sampled_from([1, 2, 5, 10, 20, 80]),
    padding_x=st.integers(min_value=0, max_value=2),
    style=st.sampled_from(STYLED),
)
def test_styled_fast_path_matches_full_render(
    text: str, width: int, padding_x: int, style: DefaultTextStyle
) -> None:
    """彩色、粗体、斜体、下划线及组合样式必须逐字节一致。"""
    assume(_is_plain_paragraph(text))
    incremental = Markdown("", padding_x, 0, NOOP_THEME, style)
    step = 1 if len(text) <= 20 else 3
    for end in range(1, len(text) + 1, step):
        prefix = text[:end]
        incremental.set_text(prefix)
        assert incremental.render(width) == _full_render(
            prefix, width, padding_x, style
        ), (prefix, width, padding_x, style)

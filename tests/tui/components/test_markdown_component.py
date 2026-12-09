"""Component-level tests for the markdown."""

from collections.abc import Callable

import pytest

from ui.tui.components.markdown import (
    DefaultTextStyle,
    Markdown,
    MarkdownOptions,
    MarkdownTheme,
)
from ui.tui.text.ansi import strip_ansi
from ui.tui.text.width import visible_width

try:
    from ui.tui.images import is_image_line  # noqa: F401

    IMAGES_AVAILABLE = True
except ImportError:  # pragma: no cover - images is part of the package
    IMAGES_AVAILABLE = False


def _identity(text: str) -> str:
    return text


NOOP_THEME = MarkdownTheme(
    heading=_identity,
    link=_identity,
    link_url=_identity,
    code=_identity,
    code_block=_identity,
    code_block_border=_identity,
    quote=_identity,
    quote_border=_identity,
    hr=_identity,
    list_bullet=_identity,
    bold=_identity,
    italic=_identity,
    strikethrough=_identity,
    underline=_identity,
)


def _bg(text: str) -> str:
    return f"\x1b[44m{text}\x1b[49m"


def _color(text: str) -> str:
    return f"\x1b[31m{text}\x1b[39m"


def make(
    text: str,
    padding_x: int = 0,
    padding_y: int = 0,
    default_text_style: DefaultTextStyle | None = None,
    options: MarkdownOptions | None = None,
) -> Markdown:
    return Markdown(text, padding_x, padding_y, NOOP_THEME, default_text_style, options)


def test_empty_text_renders_nothing() -> None:
    assert make("").render(20) == []


def test_whitespace_only_text_renders_nothing() -> None:
    assert make("   \n\t\n").render(20) == []


def test_padding_x_adds_left_and_right_margins() -> None:
    lines = make("hello", padding_x=2).render(12)

    assert lines == ["  hello     "]
    assert visible_width(lines[0]) == 12


def test_padding_y_adds_blank_lines_above_and_below() -> None:
    lines = make("hello", padding_y=1).render(10)

    assert lines == [" " * 10, "hello     ", " " * 10]


def test_padding_y_with_padding_x() -> None:
    lines = make("hi", padding_x=1, padding_y=1).render(8)

    assert lines == [" " * 8, " hi     ", " " * 8]


def test_lines_are_padded_to_the_full_width() -> None:
    lines = make("abc").render(10)

    assert lines == ["abc       "]


def test_background_covers_padding_and_empty_lines() -> None:
    styled = make(
        "hi", padding_y=1, default_text_style=DefaultTextStyle(bg_color=_bg)
    ).render(6)

    assert styled == [_bg(" " * 6), _bg("hi    "), _bg(" " * 6)]
    assert [strip_ansi(line) for line in styled] == [" " * 6, "hi    ", " " * 6]


def test_background_is_not_applied_by_default_text_style_color() -> None:
    lines = make("hi", default_text_style=DefaultTextStyle(color=_color)).render(6)

    assert lines[0].startswith("\x1b[31m")
    assert lines[0].endswith("    ")


def test_set_text_updates_rendering() -> None:
    markdown = make("first")
    assert strip_ansi(markdown.render(20)[0]).rstrip() == "first"

    markdown.set_text("second")
    assert strip_ansi(markdown.render(20)[0]).rstrip() == "second"


def test_render_is_cached_per_text_and_width() -> None:
    markdown = make("hello")

    first = markdown.render(20)
    assert markdown.render(20) is first

    wider = markdown.render(21)
    assert wider is not first
    assert markdown.render(21) is wider


def test_invalidate_drops_the_cache() -> None:
    markdown = make("hello")

    first = markdown.render(20)
    markdown.invalidate()
    second = markdown.render(20)

    assert second == first
    assert second is not first


def test_set_text_drops_the_cache() -> None:
    markdown = make("hello")

    first = markdown.render(20)
    markdown.set_text("hello")
    second = markdown.render(20)

    assert second == first
    assert second is not first


def test_tabs_are_replaced_with_three_spaces() -> None:
    lines = make("a\tb").render(20)

    assert strip_ansi(lines[0]).rstrip() == "a   b"


def test_narrow_width_still_renders_within_width() -> None:
    lines = make("abcdef", padding_x=1).render(3)

    assert lines
    for line in lines:
        assert visible_width(line) <= 3


def test_content_width_has_a_minimum_of_one() -> None:
    lines = make("ab", padding_x=2).render(2)

    assert lines


def test_wrapped_lines_respect_the_available_content_width() -> None:
    lines = make("alpha beta gamma").render(10)

    assert lines == ["alpha beta", "gamma     "]


@pytest.mark.skipif(not IMAGES_AVAILABLE, reason="ui.tui.images is unavailable")
def test_image_lines_are_not_wrapped_or_padded() -> None:
    image_line = "  \x1b_Gabc\x1b\\"
    lines = make("```\n\x1b_Gabc\x1b\\\n```").render(40)

    assert lines[1] == image_line


def test_options_are_forwarded() -> None:
    preserved = make(
        "3. first\n1. second",
        options=MarkdownOptions(preserve_ordered_list_markers=True),
    ).render(20)
    normalized = make("3. first\n1. second").render(20)

    assert [strip_ansi(line).rstrip() for line in preserved][:2] == [
        "3. first",
        "1. second",
    ]
    assert [strip_ansi(line).rstrip() for line in normalized][:2] == [
        "3. first",
        "4. second",
    ]


def test_theme_functions_receive_markdown_elements() -> None:
    calls: list[str] = []

    def recording(kind: str) -> Callable[[str], str]:
        def style(text: str) -> str:
            calls.append(kind)
            return text

        return style

    theme = MarkdownTheme(
        heading=recording("heading"),
        link=recording("link"),
        link_url=recording("linkUrl"),
        code=recording("code"),
        code_block=recording("codeBlock"),
        code_block_border=recording("codeBlockBorder"),
        quote=recording("quote"),
        quote_border=recording("quoteBorder"),
        hr=recording("hr"),
        list_bullet=recording("listBullet"),
        bold=recording("bold"),
        italic=recording("italic"),
        strikethrough=recording("strikethrough"),
        underline=recording("underline"),
    )
    markdown = Markdown("# heading\n\n- item\n\n```\ncode\n```", 0, 0, theme)
    markdown.render(40)

    assert "heading" in calls
    assert "listBullet" in calls
    assert "codeBlockBorder" in calls
    assert "codeBlock" in calls


def test_narrow_width_respects_terminal_width() -> None:
    for width in (1, 2, 3, 4):
        for text in ("hello world", "中", "```py\nx=1\n```"):
            lines = make(text, padding_x=1).render(width)
            assert all(visible_width(line) <= width for line in lines)


STREAM_DOCS = [
    "hello **world**\n\nthis is a second paragraph with `code`.\n\n",
    "intro\n\n- one\n- two\n\n  continuation\n\n- three\n\nend\n\n",
    "1. first\n\n2. second\n\n3. third\n\n",
    "> quote line\n>\n> second quote\n\nafter quote\n\n",
    "before\n\n```python\nprint('x')\n\nprint('y')\n```\n\nafter code\n\n",
    "before\n\n```python\nprint('unclosed')\n",
    "| a | b |\n|---|---|\n| 1 | 2 |\n\nafter table\n\n",
    "# heading\n\ntext\n\n## sub\n\nmore\n\n",
    "Heading\n===\n\nbody\n\n",
    "para with [link][id]\n\n[id]: https://example.com\n\n",
    "text\n\n<div>\nhtml\n</div>\n\n",
    "    indented code\n\n    more code\n\nafter\n\n",
    "a\n\n\n\nb\n\n",
    "- a\n  - nested\n  - nested two\n\n- b\n\nend\n\n",
    "> quote\n>\n> - list in quote\n> - second\n\nafter\n\n",
    "line one  \nline two\n\nnext\n\n",
    "![alt text](https://example.com/a.png)\n\nnext\n\n",
    "| left | right |\n|:-----|------:|\n| a | b |\n\nnext\n\n",
    ">> nested quote\n>> second line\n\nafter nested\n\n",
    "> quote\n>\n> - item one\n> - item two\n\nafter\n\n",
]


def assert_stream_matches(doc: str, width: int, padding_x: int) -> None:
    incremental = make("", padding_x=padding_x)
    step = 1 if len(doc) <= 120 else 7
    for size in range(1, len(doc) + 1, step):
        prefix = doc[:size]
        incremental.set_text(prefix)
        got = incremental.render(width)
        want = make(prefix, padding_x=padding_x).render(width)
        assert got == want, (prefix, width, padding_x)


def test_streaming_matches_full_render() -> None:
    for doc in STREAM_DOCS:
        for width in (20, 40, 80):
            for padding_x in (0, 1):
                assert_stream_matches(doc, width, padding_x)


def test_streaming_final_prefix_is_rendered() -> None:
    doc = "a\n\nb\n\nc\n"
    incremental = make("")
    for size in range(1, len(doc) + 1):
        incremental.set_text(doc[:size])
        incremental.render(40)
    assert incremental.render(40) == make(doc).render(40)


def test_width_change_rebuilds_streaming_cache() -> None:
    doc = "a\n\nb\n\nc\n"
    incremental = make("")
    incremental.set_text(doc)
    incremental.render(40)
    assert incremental.render(20) == make(doc).render(20)


def test_non_append_update_rebuilds_streaming_cache() -> None:
    incremental = make("a\n\nb\n")
    incremental.render(40)
    incremental.set_text("x\n\ny\n")
    assert incremental.render(40) == make("x\n\ny\n").render(40)


def test_streaming_with_background_matches_full_render() -> None:
    doc = "a\n\n- b\n- c\n\n```\ncode\n```\n\nd\n"
    style = DefaultTextStyle(bg_color=_bg)
    incremental = make("", default_text_style=style)
    for size in range(1, len(doc) + 1):
        prefix = doc[:size]
        incremental.set_text(prefix)
        assert incremental.render(24) == make(prefix, default_text_style=style).render(
            24
        )


def test_streaming_block_combinations_match_full_render() -> None:
    blocks = [
        "alpha beta\nsecond line",
        "# Title",
        "- one\n- two",
        "- one\n\n- two",
        "> one\n> two",
        "```py\nx = 1\n```",
        "| a | b |\n|---|---|\n| 1 | 2 |",
        "    indented code",
    ]
    for first in blocks:
        for second in blocks:
            doc = first + "\n\n" + second + "\n\n"
            incremental = make("")
            for size in range(1, len(doc) + 1, 3):
                prefix = doc[:size]
                incremental.set_text(prefix)
                assert incremental.render(32) == make(prefix).render(32), (
                    first,
                    second,
                    prefix,
                )

"""from ``@earendil-works/pi-tui``."""

import re
from collections.abc import Callable

import pytest

from ui.tui.components.markdown import (
    DefaultTextStyle,
    Markdown,
    MarkdownOptions,
    MarkdownTheme,
)
from ui.tui.text.ansi import AnsiCodeTracker, strip_ansi, update_tracker_from_text
from ui.tui.text.width import visible_width

try:  # capability overrides for the OSC 8 tests
    from ui.tui.images import TerminalCapabilities
    from ui.tui.images import capabilities as capabilities_module

    IMAGES_AVAILABLE = True
except ImportError:  # pragma: no cover - images is part of the package
    IMAGES_AVAILABLE = False
    TerminalCapabilities = None  # type: ignore[assignment]
    capabilities_module = None  # type: ignore[assignment]


def _sgr(open_code: str, close_code: str) -> Callable[[str], str]:
    def style(text: str) -> str:
        return f"\x1b[{open_code}m{text}\x1b[{close_code}m"

    return style


def _nested(*styles: Callable[[str], str]) -> Callable[[str], str]:
    def style(text: str) -> str:
        for inner in reversed(styles):
            text = inner(text)
        return text

    return style


BOLD = _sgr("1", "22")
DIM = _sgr("2", "22")
ITALIC = _sgr("3", "23")
UNDERLINE = _sgr("4", "24")
STRIKETHROUGH = _sgr("9", "29")
CYAN = _sgr("36", "39")
BLUE = _sgr("34", "39")
YELLOW = _sgr("33", "39")
GREEN = _sgr("32", "39")
GRAY = _sgr("90", "39")
MAGENTA = _sgr("35", "39")

DEFAULT_MARKDOWN_THEME = MarkdownTheme(
    heading=_nested(CYAN, BOLD),
    link=BLUE,
    link_url=DIM,
    code=YELLOW,
    code_block=GREEN,
    code_block_border=DIM,
    quote=ITALIC,
    quote_border=DIM,
    hr=DIM,
    list_bullet=CYAN,
    bold=BOLD,
    italic=ITALIC,
    strikethrough=STRIKETHROUGH,
    underline=UNDERLINE,
)


def _set_hyperlinks(enabled: bool) -> None:
    if not IMAGES_AVAILABLE:  # pragma: no cover - images is part of the package
        pytest.skip("ui.tui.images is unavailable")
    assert capabilities_module is not None
    assert TerminalCapabilities is not None
    capabilities_module._cached_capabilities = TerminalCapabilities(
        images=None, true_color=False, hyperlinks=enabled
    )


@pytest.fixture(autouse=True)
def _capabilities() -> object:
    if IMAGES_AVAILABLE:
        assert capabilities_module is not None
        assert TerminalCapabilities is not None
        capabilities_module._cached_capabilities = TerminalCapabilities(
            images=None, true_color=False, hyperlinks=False
        )
    yield
    if IMAGES_AVAILABLE:
        assert capabilities_module is not None
        capabilities_module._cached_capabilities = None


def render(
    text: str,
    width: int = 80,
    padding_x: int = 0,
    padding_y: int = 0,
    theme: MarkdownTheme = DEFAULT_MARKDOWN_THEME,
    default_text_style: DefaultTextStyle | None = None,
    options: MarkdownOptions | None = None,
) -> list[str]:
    return Markdown(
        text, padding_x, padding_y, theme, default_text_style, options
    ).render(width)


def plain(lines: list[str]) -> list[str]:
    return [strip_ansi(line).rstrip() for line in lines]


class TestLists:
    def test_simple_nested_list(self) -> None:
        lines = plain(render("- Item 1\n  - Nested 1.1\n  - Nested 1.2\n- Item 2"))

        assert lines
        assert any("- Item 1" in line for line in lines)
        assert any("    - Nested 1.1" in line for line in lines)
        assert any("    - Nested 1.2" in line for line in lines)
        assert any("- Item 2" in line for line in lines)

    def test_deeply_nested_list(self) -> None:
        lines = plain(render("- Level 1\n  - Level 2\n    - Level 3\n      - Level 4"))

        assert any("- Level 1" in line for line in lines)
        assert any("    - Level 2" in line for line in lines)
        assert any("        - Level 3" in line for line in lines)
        assert any("            - Level 4" in line for line in lines)

    def test_ordered_nested_list(self) -> None:
        lines = plain(
            render("1. First\n   1. Nested first\n   2. Nested second\n2. Second")
        )

        assert any("1. First" in line for line in lines)
        assert any("    1. Nested first" in line for line in lines)
        assert any("    2. Nested second" in line for line in lines)
        assert any("2. Second" in line for line in lines)

    def test_normalize_ordered_list_markers_by_default(self) -> None:
        lines = plain(render("1. alpha\n1. beta\n1. gamma"))

        assert lines == ["1. alpha", "2. beta", "3. gamma"]

    def test_preserve_source_list_markers_when_configured(self) -> None:
        lines = plain(
            render(
                "  4. forth\n  3. third\n\n10) ten\n7) seven\n\n+ plus\n* star\n- minus\n+",
                options=MarkdownOptions(preserve_ordered_list_markers=True),
            )
        )

        assert lines == [
            "4. forth",
            "3. third",
            "",
            "10) ten",
            "7) seven",
            "",
            "+ plus",
            "* star",
            "- minus",
            "+",
        ]

    def test_preserve_markers_does_not_steal_quoted_list_markers(self) -> None:
        lines = plain(
            render(
                "> 1. quoted\n\n4. after",
                options=MarkdownOptions(preserve_ordered_list_markers=True),
            )
        )

        assert lines == ["│ 1. quoted", "", "4. after"]

    def test_preserve_markers_for_nested_lists(self) -> None:
        lines = plain(
            render(
                "- a\n  1. nested one\n  2. nested two",
                options=MarkdownOptions(preserve_ordered_list_markers=True),
            )
        )

        assert lines == ["- a", "    1. nested one", "    2. nested two"]

    def test_mixed_ordered_and_unordered_nested_lists(self) -> None:
        lines = plain(
            render(
                "1. Ordered item\n   - Unordered nested\n   - Another nested\n"
                "2. Second ordered\n   - More nested"
            )
        )

        assert any("1. Ordered item" in line for line in lines)
        assert any("    - Unordered nested" in line for line in lines)
        assert any("2. Second ordered" in line for line in lines)

    def test_blank_lines_between_loose_list_items(self) -> None:
        lines = plain(
            render(
                "1. Lorem ipsum dolor sit amet.\n\n"
                "   Ut enim ad minim veniam.\n\n"
                "2. Duis aute irure dolor.\n\n"
                "   Excepteur sint occaecat cupidatat.\n\n"
                "3. Beep boop"
            )
        )

        assert lines == [
            "1. Lorem ipsum dolor sit amet.",
            "",
            "   Ut enim ad minim veniam.",
            "",
            "2. Duis aute irure dolor.",
            "",
            "   Excepteur sint occaecat cupidatat.",
            "",
            "3. Beep boop",
        ]

    def test_task_list_markers(self) -> None:
        lines = plain(render("- [ ] beep\n- [x] boop"))

        assert lines == ["- [ ] beep", "- [x] boop"]

    def test_numbering_preserved_when_code_blocks_are_not_indented(self) -> None:
        lines = plain(
            render(
                "1. First item\n\n```typescript\n// code block\n```\n\n"
                "2. Second item\n\n```typescript\n// another code block\n```\n\n"
                "3. Third item"
            )
        )

        numbered = [line.strip() for line in lines if re.match(r"^\d+\.", line.strip())]

        assert len(numbered) == 3, numbered
        assert numbered[0].startswith("1.")
        assert numbered[1].startswith("2.")
        assert numbered[2].startswith("3.")

    def test_wrapped_unordered_list_lines_are_indented(self) -> None:
        lines = plain(render("- alpha beta gamma delta epsilon", 20))

        assert lines == ["- alpha beta gamma", "  delta epsilon"]

    def test_wrapped_ordered_list_lines_are_indented(self) -> None:
        lines = plain(render("1. alpha beta gamma delta epsilon", 20))

        assert lines == ["1. alpha beta gamma", "   delta epsilon"]

    def test_wrapped_ordered_list_lines_with_multi_digit_markers(self) -> None:
        lines = plain(render("10. alpha beta gamma delta epsilon", 21))

        assert lines == ["10. alpha beta gamma", "    delta epsilon"]

    def test_wrapped_nested_list_lines_are_indented(self) -> None:
        lines = plain(render("- parent\n  - alpha beta gamma delta epsilon", 24))

        assert lines == ["- parent", "    - alpha beta gamma", "      delta epsilon"]

    def test_wrapped_nested_list_lines_under_ordered_parents(self) -> None:
        lines = plain(render("1. parent\n   - alpha beta gamma delta epsilon", 24))

        assert lines == ["1. parent", "    - alpha beta gamma", "      delta epsilon"]

    def test_blockquotes_inside_list_items(self) -> None:
        lines = plain(render("- > alpha beta gamma delta epsilon zeta", 24))

        assert lines == ["- │ alpha beta gamma", "  │ delta epsilon zeta"]

    def test_code_blocks_inside_list_items(self) -> None:
        lines = plain(
            render("- ```ts\n  alpha beta gamma delta epsilon zeta\n  ```", 24)
        )

        assert lines == [
            "- ```ts",
            "    alpha beta gamma",
            "  delta epsilon zeta",
            "  ```",
        ]


class TestTables:
    def test_simple_table(self) -> None:
        lines = plain(
            render("| Name | Age |\n| --- | --- |\n| Alice | 30 |\n| Bob | 25 |")
        )

        assert any("Name" in line for line in lines)
        assert any("Age" in line for line in lines)
        assert any("Alice" in line for line in lines)
        assert any("Bob" in line for line in lines)
        assert any("│" in line for line in lines)
        assert any("─" in line for line in lines)

    def test_row_dividers_between_data_rows(self) -> None:
        lines = plain(
            render("| Name | Age |\n| --- | --- |\n| Alice | 30 |\n| Bob | 25 |")
        )

        divider_lines = [line for line in lines if "┼" in line]
        assert len(divider_lines) == 2

    def test_column_width_is_at_least_the_longest_word(self) -> None:
        longest_word = "superlongword"
        lines = plain(
            render(
                f"| Column One | Column Two |\n| --- | --- |\n"
                f"| {longest_word} short | otherword |\n| small | tiny |",
                32,
            )
        )

        data_line = next(line for line in lines if longest_word in line)
        segments = data_line.split("│")[1:-1]
        first_column_width = len(segments[0]) - 2

        assert first_column_width >= len(longest_word)

    def test_table_with_alignment(self) -> None:
        lines = plain(
            render(
                "| Left | Center | Right |\n| :--- | :---: | ---: |\n"
                "| A | B | C |\n| Long text | Middle | End |"
            )
        )

        assert any("Left" in line for line in lines)
        assert any("Center" in line for line in lines)
        assert any("Right" in line for line in lines)
        assert any("Long text" in line for line in lines)

    def test_tables_with_varying_column_widths(self) -> None:
        lines = plain(
            render(
                "| Short | Very long column header |\n| --- | --- |\n"
                "| A | This is a much longer cell content |\n| B | Short |"
            )
        )

        assert lines
        assert any("Very long column header" in line for line in lines)
        assert any("This is a much longer cell content" in line for line in lines)

    def test_table_cells_wrap_when_table_exceeds_available_width(self) -> None:
        lines = plain(
            render(
                "| Command | Description | Example |\n| --- | --- | --- |\n"
                "| npm install | Install all dependencies | npm install |\n"
                "| npm run build | Build the project | npm run build |",
                50,
            )
        )

        for line in lines:
            assert len(line) <= 50, f"Line exceeds width 50: {line!r}"

        joined = " ".join(lines)
        assert "Command" in joined
        assert "Description" in joined
        assert "npm install" in joined
        assert "Install" in joined

    def test_long_cell_content_wraps_to_multiple_lines(self) -> None:
        lines = plain(
            render(
                "| Header |\n| --- |\n| This is a very long cell content that should wrap |",
                25,
            )
        )

        data_rows = [line for line in lines if line.startswith("│")]
        assert len(data_rows) > 2, data_rows

        joined = " ".join(lines)
        assert "very long" in joined
        assert "cell content" in joined
        assert "should wrap" in joined

    def test_long_unbroken_tokens_wrap_inside_cells(self) -> None:
        url = "https://example.com/this/is/a/very/long/url/that/should/wrap"
        lines = plain(render(f"| Value |\n| --- |\n| prefix {url} |", 30))

        for line in lines:
            assert len(line) <= 30, f"Line exceeds width 30: {line!r}"

        table_lines = [line for line in lines if line.startswith("│")]
        assert table_lines
        for line in table_lines:
            assert line.count("│") == 2, line

        extracted = re.sub(r"[│├┤─\s]", "", "".join(lines))
        assert "prefix" in extracted
        assert url in extracted

    def test_styled_inline_code_wraps_without_breaking_borders(self) -> None:
        lines = render("| Code |\n| --- |\n| `averyveryveryverylongidentifier` |", 20)
        joined_output = "\n".join(lines)

        assert "\x1b[33m" in joined_output

        plain_lines = plain(lines)
        for line in plain_lines:
            assert len(line) <= 20, f"Line exceeds width 20: {line!r}"

        table_lines = [line for line in plain_lines if line.startswith("│")]
        for line in table_lines:
            assert line.count("│") == 2, line

    def test_extremely_narrow_width(self) -> None:
        lines = plain(render("| A | B | C |\n| --- | --- | --- |\n| 1 | 2 | 3 |", 15))

        assert lines
        for line in lines:
            assert len(line) <= 15, f"Line exceeds width 15: {line!r}"

    def test_table_fitting_naturally(self) -> None:
        lines = plain(render("| A | B |\n| --- | --- |\n| 1 | 2 |"))

        header_line = next(line for line in lines if "A" in line and "B" in line)
        assert "│" in header_line
        assert any("├" in line and "┼" in line for line in lines)
        data_line = next(line for line in lines if "1" in line and "2" in line)
        assert data_line

    def test_padding_x_respected_when_calculating_table_width(self) -> None:
        lines = plain(
            render(
                "| Column One | Column Two |\n| --- | --- |\n| Data 1 | Data 2 |",
                40,
                padding_x=2,
            )
        )

        for line in lines:
            assert len(line) <= 40, f"Line exceeds width 40: {line!r}"

        table_row = next(line for line in lines if "│" in line)
        assert table_row.startswith("  ")

    def test_no_trailing_blank_line_when_table_is_last_block(self) -> None:
        lines = plain(render("| Name |\n| --- |\n| Alice |"))

        assert lines[-1] != ""


class TestCombinedFeatures:
    def test_lists_and_tables_together(self) -> None:
        lines = plain(
            render(
                "# Test Document\n\n- Item 1\n  - Nested item\n- Item 2\n\n"
                "| Col1 | Col2 |\n| --- | --- |\n| A | B |"
            )
        )

        assert any("Test Document" in line for line in lines)
        assert any("- Item 1" in line for line in lines)
        assert any("    - Nested item" in line for line in lines)
        assert any("Col1" in line for line in lines)
        assert any("│" in line for line in lines)


class TestPreStyledText:
    def test_preserves_gray_italic_styling_after_inline_code(self) -> None:
        lines = render(
            "This is thinking with `inline code` and more text after",
            padding_x=1,
            default_text_style=DefaultTextStyle(color=GRAY, italic=True),
        )
        joined_output = "\n".join(lines)

        assert "inline code" in joined_output
        assert "\x1b[90m" in joined_output
        assert "\x1b[3m" in joined_output
        assert "\x1b[33m" in joined_output

    def test_preserves_gray_italic_styling_after_bold_text(self) -> None:
        lines = render(
            "This is thinking with **bold text** and more after",
            padding_x=1,
            default_text_style=DefaultTextStyle(color=GRAY, italic=True),
        )
        joined_output = "\n".join(lines)

        assert "bold text" in joined_output
        assert "\x1b[90m" in joined_output
        assert "\x1b[3m" in joined_output
        assert "\x1b[1m" in joined_output


class TestSpacingAfterCodeBlocks:
    def test_only_one_blank_line_between_code_block_and_paragraph(self) -> None:
        lines = plain(
            render(
                'hello world\n\n```js\nconst hello = "world";\n```\n\nagain, hello world'
            )
        )

        closing_index = lines.index("```")
        after = lines[closing_index + 1 :]
        empty_line_count = next(i for i, line in enumerate(after) if line != "")

        assert empty_line_count == 1

    @pytest.mark.parametrize(
        "text",
        [
            "hello this is text\n```\ncode block\n```\nmore text",
            "hello this is text\n\n```\ncode block\n```\n\nmore text",
        ],
    )
    def test_normalize_paragraph_and_code_block_spacing(self, text: str) -> None:
        lines = plain(render(text))

        assert lines == [
            "hello this is text",
            "",
            "```",
            "  code block",
            "```",
            "",
            "more text",
        ]

    @pytest.mark.parametrize(
        "text",
        [
            "```js\nconst hello = 'world';\n```",
            "hello world\n\n```js\nconst hello = 'world';\n```",
        ],
    )
    def test_no_trailing_blank_line_when_code_block_is_last(self, text: str) -> None:
        lines = plain(render(text))

        assert lines[-1] != ""


class TestSpacingAfterDividers:
    def test_only_one_blank_line_between_divider_and_paragraph(self) -> None:
        lines = plain(render("hello world\n\n---\n\nagain, hello world"))

        divider_index = next(i for i, line in enumerate(lines) if "─" in line)
        after = lines[divider_index + 1 :]
        empty_line_count = next(i for i, line in enumerate(after) if line != "")

        assert empty_line_count == 1

    def test_no_trailing_blank_line_when_divider_is_last(self) -> None:
        lines = plain(render("---"))

        assert lines[-1] != ""


class TestSpacingAfterHeadings:
    def test_only_one_blank_line_between_heading_and_paragraph(self) -> None:
        lines = plain(render("# Hello\n\nThis is a paragraph"))

        heading_index = next(i for i, line in enumerate(lines) if "Hello" in line)
        after = lines[heading_index + 1 :]
        empty_line_count = next(i for i, line in enumerate(after) if line != "")

        assert empty_line_count == 1

    def test_no_trailing_blank_line_when_heading_is_last(self) -> None:
        lines = plain(render("# Hello"))

        assert lines[-1] != ""


class TestSpacingAfterBlockquotes:
    def test_only_one_blank_line_between_blockquote_and_paragraph(self) -> None:
        lines = plain(render("hello world\n\n> This is a quote\n\nagain, hello world"))

        quote_index = next(
            i for i, line in enumerate(lines) if "This is a quote" in line
        )
        after = lines[quote_index + 1 :]
        empty_line_count = next(i for i, line in enumerate(after) if line != "")

        assert empty_line_count == 1

    def test_no_trailing_blank_line_when_blockquote_is_last(self) -> None:
        lines = plain(render("> This is a quote"))

        assert lines[-1] != ""


class TestBlockquotesWithMultilineContent:
    def test_lazy_continuation_blockquote_styling(self) -> None:
        lines = render(">Foo\nbar", default_text_style=DefaultTextStyle(color=MAGENTA))

        plain_lines = plain(lines)
        quoted_lines = [line for line in plain_lines if line.startswith("│ ")]
        assert len(quoted_lines) == 2, plain_lines

        foo_line = next(line for line in lines if "Foo" in line)
        bar_line = next(line for line in lines if "bar" in line)
        assert "\x1b[3m" in foo_line
        assert "\x1b[3m" in bar_line
        assert "\x1b[35m" not in foo_line
        assert "\x1b[35m" not in bar_line

    def test_explicit_multiline_blockquote_styling(self) -> None:
        lines = render(">Foo\n>bar", default_text_style=DefaultTextStyle(color=CYAN))

        quoted_lines = [line for line in plain(lines) if line.startswith("│ ")]
        assert len(quoted_lines) == 2

        foo_line = next(line for line in lines if "Foo" in line)
        bar_line = next(line for line in lines if "bar" in line)
        assert "\x1b[3m" in foo_line
        assert "\x1b[3m" in bar_line
        assert "\x1b[36m" not in foo_line
        assert "\x1b[36m" not in bar_line

    def test_list_content_inside_blockquotes(self) -> None:
        lines = plain(render("> 1. bla bla\n> - nested bullet"))

        quoted_lines = [line for line in lines if line.startswith("│ ")]
        assert any("1. bla bla" in line for line in quoted_lines)
        assert any("- nested bullet" in line for line in quoted_lines)

    def test_long_blockquote_lines_wrap_with_border(self) -> None:
        long_text = "This is a very long blockquote line that should wrap to multiple lines when rendered"
        lines = plain(render(f"> {long_text}", 30))

        content_lines = [line for line in lines if line]
        assert len(content_lines) > 1

        for line in content_lines:
            assert line.startswith("│ "), line

        joined = " ".join(content_lines)
        assert "very long" in joined
        assert "blockquote" in joined
        assert "multiple" in joined

    def test_wrapped_blockquote_lines_are_indented_with_styling(self) -> None:
        lines = render(
            "> This is styled text that is long enough to wrap",
            25,
            default_text_style=DefaultTextStyle(color=YELLOW, italic=True),
        )

        content_lines = [line for line in plain(lines) if line]
        for line in content_lines:
            assert line.startswith("│ "), line

        all_output = "\n".join(lines)
        assert "\x1b[3m" in all_output
        assert "\x1b[33m" not in all_output

    def test_inline_formatting_reapplies_quote_styling(self) -> None:
        lines = render("> Quote with **bold** and `code`")

        plain_lines = plain(lines)
        assert any(line.startswith("│ ") for line in plain_lines)

        all_plain = " ".join(plain_lines)
        assert "Quote with" in all_plain
        assert "bold" in all_plain
        assert "code" in all_plain

        all_output = "\n".join(lines)
        assert "\x1b[1m" in all_output
        assert "\x1b[33m" in all_output
        assert "\x1b[3m" in all_output


class TestHeadingWithInlineCode:
    def test_preserves_heading_styling_after_inline_code(self) -> None:
        lines = render("### Why `sourceInfo` should not be optional")
        joined_output = "\n".join(lines)

        assert "\x1b[33m" in joined_output

        after_code_index = joined_output.index("should not be optional")
        preceding_chunk = joined_output[
            max(0, after_code_index - 40) : after_code_index
        ]
        assert "\x1b[1m" in preceding_chunk
        assert "\x1b[36m" in preceding_chunk

    def test_preserves_heading_styling_after_inline_code_for_h1(self) -> None:
        lines = render("# Title with `code` inside")
        joined_output = "\n".join(lines)

        after_code_index = joined_output.index("inside")
        preceding_chunk = joined_output[
            max(0, after_code_index - 40) : after_code_index
        ]
        assert "\x1b[1m" in preceding_chunk
        assert "\x1b[36m" in preceding_chunk
        assert "\x1b[4m" in preceding_chunk

    def test_does_not_leak_h1_underline_into_padding(self) -> None:
        md = Markdown(
            "# Important distinction from `open()`", 0, 0, DEFAULT_MARKDOWN_THEME
        )
        rendered_line = md.render(80)[0]

        assert rendered_line
        assert visible_width(rendered_line.strip()) > 0

        tracker = AnsiCodeTracker()
        update_tracker_from_text(rendered_line, tracker)
        assert tracker.underline is False

    def test_preserves_heading_styling_after_bold_text(self) -> None:
        lines = render("## Heading with **bold** and more")
        joined_output = "\n".join(lines)

        after_bold_index = joined_output.index("and more")
        preceding_chunk = joined_output[
            max(0, after_bold_index - 40) : after_bold_index
        ]
        assert "\x1b[1m" in preceding_chunk
        assert "\x1b[36m" in preceding_chunk


class TestStrikethroughSyntax:
    def test_double_tilde_renders_strikethrough(self) -> None:
        lines = render("Use ~~strikethrough~~ here")
        joined_output = "\n".join(lines)
        joined_plain = " ".join(plain(lines))

        assert "\x1b[9m" in joined_output
        assert "strikethrough" in joined_plain
        assert "~~strikethrough~~" not in joined_plain

    def test_single_tilde_stays_plain_text(self) -> None:
        lines = render("Use ~strikethrough~ literally")
        joined_output = "\n".join(lines)
        joined_plain = " ".join(plain(lines))

        assert "~strikethrough~" in joined_plain
        assert "\x1b[9m" not in joined_output


class TestLinks:
    def test_autolinked_emails_are_not_duplicated(self) -> None:
        lines = plain(render("Contact user@example.com for help"))
        joined_plain = " ".join(lines)

        assert "user@example.com" in joined_plain
        assert "mailto:" not in joined_plain

    def test_bare_urls_are_not_duplicated(self) -> None:
        lines = plain(render("Visit https://example.com for more"))
        joined_plain = " ".join(lines)

        assert joined_plain.count("https://example.com") == 1

    def test_url_in_parentheses_when_hyperlinks_are_not_supported(self) -> None:
        _set_hyperlinks(False)
        lines = plain(render("[click here](https://example.com)"))
        joined_plain = " ".join(lines)

        assert "click here" in joined_plain
        assert "(https://example.com)" in joined_plain

    def test_mailto_url_in_parentheses_without_hyperlinks(self) -> None:
        _set_hyperlinks(False)
        lines = plain(render("[Email me](mailto:test@example.com)"))
        joined_plain = " ".join(lines)

        assert "Email me" in joined_plain
        assert "(mailto:test@example.com)" in joined_plain

    def test_emits_osc8_hyperlink_when_supported(self) -> None:
        _set_hyperlinks(True)
        lines = render("[click here](https://example.com)")
        joined = "".join(lines)

        assert "\x1b]8;;https://example.com\x1b\\" in joined
        assert "\x1b]8;;\x1b\\" in joined
        assert "click here" in "".join(plain(lines))
        assert "(https://example.com)" not in "".join(plain(lines))

    def test_osc8_for_mailto_links(self) -> None:
        _set_hyperlinks(True)
        lines = render("[Email me](mailto:test@example.com)")
        joined = "".join(lines)

        assert "\x1b]8;;mailto:test@example.com\x1b\\" in joined
        assert "\x1b]8;;\x1b\\" in joined

    def test_osc8_for_bare_urls(self) -> None:
        _set_hyperlinks(True)
        lines = render("Visit https://example.com for more")
        joined = "".join(lines)

        assert "\x1b]8;;https://example.com\x1b\\" in joined
        assert "(https://example.com)" not in "".join(plain(lines))


class TestHtmlLikeTags:
    def test_html_like_tags_render_as_text(self) -> None:
        lines = plain(
            render(
                "This is text with <thinking>hidden content</thinking> that should be visible"
            )
        )
        joined_plain = " ".join(lines)

        assert "hidden content" in joined_plain or "<thinking>" in joined_plain

    def test_html_inside_code_blocks_is_visible(self) -> None:
        lines = plain(render("```html\n<div>Some HTML</div>\n```"))
        joined_plain = "\n".join(lines)

        assert "<div>" in joined_plain
        assert "</div>" in joined_plain


class TestStreamingCodeFences:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            (
                "```ts\nconst x = 1;\n``",
                ["```ts", "  const x = 1;", "```"],
            ),
            (
                "```md\nnot a closing fence:\n``\n```",
                ["```md", "  not a closing fence:", "  ``", "```"],
            ),
            ("```ts\n``", ["```ts", "", "```"]),
            ("````\n```", ["```", "", "```"]),
            ("~~~~~\n~~~~", ["```", "", "```"]),
            (
                "```md\nnot a closing fence:\n``\n```\n\nafter",
                ["```md", "  not a closing fence:", "  ``", "```", "", "after"],
            ),
        ],
    )
    def test_partial_closing_fence_is_stabilized(
        self, text: str, expected: list[str]
    ) -> None:
        assert plain(render(text)) == expected

    def test_partial_and_complete_fences_render_the_same_line_count(self) -> None:
        partial = render("```ts\nconst x = 1;\n``")
        complete = render("```ts\nconst x = 1;\n```")

        assert len(partial) == len(complete)


class TestEntitiesAndImages:
    def test_entities_are_unescaped_in_text(self) -> None:
        lines = plain(render("AT&amp;T and &lt;tag&gt; and &#169;"))

        assert lines[0] == "AT&T and <tag> and ©"

    def test_entities_are_not_unescaped_inside_code_spans(self) -> None:
        lines = plain(render("`AT&amp;T`"))

        assert lines[0] == "AT&amp;T"

    def test_images_render_alt_text_only(self) -> None:
        lines = plain(render("![alt text](img.png) and ![](empty.png)"))

        assert lines[0] == "alt text and"

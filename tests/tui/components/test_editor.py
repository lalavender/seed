"""Tests for the Editor component port."""

import pytest

from ui.tui.component import CURSOR_MARKER
from ui.tui.components.editor import (
    Editor,
    EditorOptions,
    EditorTheme,
    TextSegment,
    is_paste_marker,
    word_wrap_line,
)
from ui.tui.editor_component import EditorComponent
from ui.tui.text.ansi import strip_ansi
from ui.tui.text.width import visible_width

UP = "\x1b[A"
DOWN = "\x1b[B"
RIGHT = "\x1b[C"
LEFT = "\x1b[D"
DELETE = "\x1b[3~"
BACKSPACE = "\x7f"
CTRL_A = "\x01"
CTRL_K = "\x0b"
CTRL_U = "\x15"
CTRL_W = "\x17"
CTRL_Y = "\x19"
ALT_Y = "\x1by"
UNDO = "\x1b[45;5u"
PASTE_START = "\x1b[200~"
PASTE_END = "\x1b[201~"


class FakeTerminal:
    def __init__(self, rows: int = 24) -> None:
        self.rows = rows
        self.columns = 80


class FakeTUI:
    def __init__(self, rows: int = 24) -> None:
        self.terminal = FakeTerminal(rows)
        self.render_requests = 0

    def request_render(self, force: bool = False) -> None:
        self.render_requests += 1

    def terminal_size(self) -> tuple[int, int]:
        return self.terminal.columns, self.terminal.rows


THEME = EditorTheme(border_color=lambda text: text)


def make_editor(rows: int = 24, padding_x: int | None = None) -> Editor:
    options = EditorOptions(padding_x=padding_x) if padding_x is not None else None
    return Editor(FakeTUI(rows), THEME, options)


def type_text(editor: Editor, text: str) -> None:
    for char in text:
        editor.handle_input(char)


def cursor(editor: Editor) -> dict[str, int]:
    return {"line": editor._state.cursor_line, "col": editor._state.cursor_col}


def logical_lines(editor: Editor) -> list[str]:
    return list(editor._state.lines)


def content_lines(editor: Editor, width: int) -> list[str]:
    return [strip_ansi(line).rstrip() for line in editor.render(width)[1:-1]]


def paste_marker(editor: Editor, line_count: int = 20) -> None:
    content = "\n".join(f"line{i}" for i in range(line_count))
    editor.handle_input(f"{PASTE_START}{content}{PASTE_END}")


# ----------------------------------------------------------------------
# Text editing
# ----------------------------------------------------------------------


def test_insert_and_backspace_handles_unicode():
    editor = make_editor()
    type_text(editor, "Hello äöü 😀")
    assert editor.get_text() == "Hello äöü 😀"

    editor.handle_input(BACKSPACE)
    assert editor.get_text() == "Hello äöü "


def test_deletes_whole_emoji_with_one_backspace():
    editor = make_editor()
    type_text(editor, "😀👍")
    editor.handle_input(BACKSPACE)
    assert editor.get_text() == "😀"


def test_forward_delete_removes_whole_grapheme():
    editor = make_editor()
    editor.set_text("😀👍")
    editor.handle_input(CTRL_A)
    editor.handle_input(DELETE)
    assert editor.get_text() == "👍"


def test_newline_splits_line_and_backspace_merges():
    editor = make_editor()
    editor.set_text("abc")
    editor.handle_input(LEFT)
    editor.handle_input("\n")
    assert editor.get_text() == "ab\nc"
    assert cursor(editor) == {"line": 1, "col": 0}

    editor.handle_input(BACKSPACE)
    assert editor.get_text() == "abc"
    assert cursor(editor) == {"line": 0, "col": 2}


def test_cursor_moves_across_emoji_as_single_grapheme():
    editor = make_editor()
    type_text(editor, "😀👍🎉")
    editor.handle_input(LEFT)
    editor.handle_input(LEFT)
    type_text(editor, "x")
    assert editor.get_text() == "😀x👍🎉"


def test_cursor_moves_across_cjk_characters():
    editor = make_editor()
    editor.set_text("日本語")
    editor.handle_input(CTRL_A)
    editor.handle_input(RIGHT)
    assert cursor(editor) == {"line": 0, "col": 1}
    editor.handle_input(RIGHT)
    assert cursor(editor) == {"line": 0, "col": 2}
    editor.handle_input(LEFT)
    assert cursor(editor) == {"line": 0, "col": 1}


def test_insert_at_cursor_after_unicode_movement():
    editor = make_editor()
    type_text(editor, "äöü")
    editor.handle_input(LEFT)
    editor.handle_input(LEFT)
    type_text(editor, "x")
    assert editor.get_text() == "äxöü"


def test_set_text_normalizes_line_endings_and_tabs():
    editor = make_editor()
    editor.set_text("a\r\nb\tc\rd")
    assert editor.get_text() == "a\nb    c\nd"


def test_logical_lines_returns_copy():
    editor = make_editor()
    editor.set_text("a\nb")
    lines = logical_lines(editor)
    assert lines == ["a", "b"]
    lines[0] = "mutated"
    assert logical_lines(editor) == ["a", "b"]


# ----------------------------------------------------------------------
# Word navigation and deletion
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("foo bar baz", "foo bar "),
        ("foo bar   ", "foo "),
        ("foo bar...", "foo bar"),
        ("foo.bar", "foo."),
        ("foo:bar", "foo:"),
        ("line one\nline two", "line one\nline "),
        ("line one\n", "line one"),
    ],
)
def test_ctrl_w_deletes_word_backwards(text, expected):
    editor = make_editor()
    editor.set_text(text)
    editor.handle_input(CTRL_W)
    assert editor.get_text() == expected


def test_ctrl_w_is_grapheme_safe_and_alt_backspace_matches():
    editor = make_editor()
    editor.set_text("foo 😀😀 bar")
    editor.handle_input(CTRL_W)
    assert editor.get_text() == "foo 😀😀 "
    editor.handle_input(CTRL_W)
    assert editor.get_text() == "foo "

    editor.set_text("foo bar")
    editor.handle_input("\x1b\x7f")  # Alt+Backspace
    assert editor.get_text() == "foo "


def test_ctrl_left_right_word_navigation():
    editor = make_editor()
    editor.set_text("foo bar... baz")

    expected_back = [11, 7, 4]
    for target in expected_back:
        editor.handle_input("\x1b[1;5D")
        assert cursor(editor) == {"line": 0, "col": target}

    expected_forward = [7, 10, 14]
    for target in expected_forward:
        editor.handle_input("\x1b[1;5C")
        assert cursor(editor) == {"line": 0, "col": target}


def test_word_navigation_stops_at_fullwidth_punctuation():
    editor = make_editor()
    editor.set_text("你好，世界")

    assert [_press(editor, "\x1b[1;5D") for _ in range(3)] == [3, 2, 0]
    assert [_press(editor, "\x1b[1;5C") for _ in range(3)] == [2, 3, 5]


def test_word_navigation_mixed_cjk_and_ascii():
    editor = make_editor()
    editor.set_text("hello你好，world世界")

    assert [_press(editor, "\x1b[1;5D") for _ in range(5)] == [13, 8, 7, 5, 0]
    assert [_press(editor, "\x1b[1;5C") for _ in range(5)] == [5, 7, 8, 13, 15]


def _press(editor: Editor, data: str) -> int:
    editor.handle_input(data)
    return cursor(editor)["col"]


# ----------------------------------------------------------------------
# Character jump (Ctrl+] / Ctrl+Alt+])
# ----------------------------------------------------------------------


def test_jump_forward_and_backward_to_character():
    editor = make_editor()
    editor.set_text("hello world")
    editor.handle_input(CTRL_A)

    editor.handle_input("\x1d")  # Ctrl+]
    editor.handle_input("o")
    assert cursor(editor) == {"line": 0, "col": 4}

    editor.handle_input("\x1d")
    editor.handle_input("o")
    assert cursor(editor) == {"line": 0, "col": 7}

    editor.handle_input("\x1b\x1d")  # Ctrl+Alt+]
    editor.handle_input("o")
    assert cursor(editor) == {"line": 0, "col": 4}


def test_jump_across_lines_and_case_sensitive():
    editor = make_editor()
    editor.set_text("abc\ndef\nghi")
    editor.handle_input(UP)
    editor.handle_input(UP)
    editor.handle_input(CTRL_A)

    editor.handle_input("\x1d")
    editor.handle_input("g")
    assert cursor(editor) == {"line": 2, "col": 0}

    editor.set_text("Hello World")
    editor.handle_input(CTRL_A)
    editor.handle_input("\x1d")
    editor.handle_input("h")
    assert cursor(editor) == {"line": 0, "col": 0}

    editor.handle_input("\x1d")
    editor.handle_input("W")
    assert cursor(editor) == {"line": 0, "col": 6}


def test_jump_mode_cancels_on_repeat_and_escape():
    editor = make_editor()
    editor.set_text("hello")
    editor.handle_input(CTRL_A)

    editor.handle_input("\x1d")
    editor.handle_input("\x1d")
    editor.handle_input("o")
    assert editor.get_text() == "ohello"

    editor = make_editor()
    editor.set_text("hello")
    editor.handle_input(CTRL_A)
    editor.handle_input("\x1d")
    editor.handle_input("\x1b")
    assert cursor(editor) == {"line": 0, "col": 0}
    editor.handle_input("o")
    assert editor.get_text() == "ohello"


# ----------------------------------------------------------------------
# Word wrap
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "width", "expected"),
    [
        ("hello world test", 11, ["hello ", "world test"]),
        ("hello world test", 12, ["hello world ", "test"]),
        ("aaaaaaaaaaaa aaaa", 12, ["aaaaaaaaaaaa", " aaaa"]),
        ("      aaaaaaaaaaaa", 12, ["      ", "aaaaaaaaaaaa"]),
        (
            "Lorem ipsum dolor sit amet,    consectetur",
            30,
            ["Lorem ipsum dolor sit ", "amet,    consectetur"],
        ),
        (
            "Lorem ipsum dolor sit amet,               consectetur",
            30,
            ["Lorem ipsum dolor sit ", "amet,               ", "consectetur"],
        ),
        ("", 40, [""]),
        ("1234567890", 10, ["1234567890"]),
    ],
)
def test_word_wrap_line_matches_upstream(line, width, expected):
    assert [chunk.text for chunk in word_wrap_line(line, width)] == expected


def test_word_wrap_keeps_wide_char_inside_width():
    line = " " + ("a" * 186) + "你"
    chunks = word_wrap_line(line, 187)
    assert all(visible_width(chunk.text) <= 187 for chunk in chunks)
    assert "".join(line[c.start_index : c.end_index] for c in chunks) == line


def test_word_wrap_splits_oversized_atomic_segment():
    marker = "[paste #1 +20 lines]"
    line = "A" + marker + "B"
    segments = [
        TextSegment("A", 0),
        TextSegment(marker, 1),
        TextSegment("B", 1 + len(marker)),
    ]

    chunks = word_wrap_line(line, 10, segments)

    assert chunks[0].text == "A"
    assert all(visible_width(chunk.text) <= 10 for chunk in chunks)
    assert "".join(line[c.start_index : c.end_index] for c in chunks) == line


def test_word_wrap_cjk_allows_break_between_characters():
    chunks = word_wrap_line("日本語テスト", 10)
    assert [chunk.text for chunk in chunks] == ["日本語テス", "ト"]


# ----------------------------------------------------------------------
# Rendering
# ----------------------------------------------------------------------


def test_render_fills_every_line_to_width():
    editor = make_editor()
    editor.set_text("hello world")
    lines = editor.render(20)

    assert len(lines) == 3
    assert all(visible_width(line) == 20 for line in lines)
    assert strip_ansi(lines[1]).rstrip() == "hello world"
    assert "\x1b[7m" in lines[1]  # fake cursor


def test_render_wraps_cjk_at_width():
    editor = make_editor()
    editor.set_text("日本語テスト")
    lines = editor.render(11)

    assert content_lines(editor, 11) == ["日本語テス", "ト"]
    assert all(visible_width(line) == 11 for line in lines)


def test_render_wraps_wide_emoji_without_exceeding_width():
    editor = make_editor()
    editor.set_text("✅" * 6)
    lines = editor.render(10)

    assert len(lines) == 4  # top border + 2 content lines + bottom border
    assert all(visible_width(line) == 10 for line in lines)


@pytest.mark.parametrize("text", ["ำabc", "ຳabc"])
def test_render_thai_lao_am_cluster_has_no_width_drift(text):
    editor = make_editor()
    editor.set_text(text)
    assert all(visible_width(line) == 8 for line in editor.render(8))


def test_render_cursor_marker_only_when_focused():
    editor = make_editor()
    editor.set_text("ab")
    assert CURSOR_MARKER not in editor.render(10)[1]

    editor.set_focused(True)
    assert CURSOR_MARKER in editor.render(10)[1]


def test_render_with_padding():
    editor = make_editor(padding_x=1)
    editor.set_text("hello")
    lines = editor.render(10)

    assert all(visible_width(line) == 10 for line in lines)
    assert strip_ansi(lines[1]).startswith(" hello")


def test_set_padding_requests_render():
    tui = FakeTUI()
    editor = Editor(tui, THEME)
    editor.set_padding_x(2)
    assert editor.get_padding_x() == 2
    assert tui.render_requests == 1

    editor.set_autocomplete_max_visible(101)
    assert editor.get_autocomplete_max_visible() == 20


def test_vertical_scrolling_keeps_cursor_visible():
    editor = make_editor(rows=24)  # max 7 visible content lines
    editor.set_text("\n".join(f"line {i}" for i in range(20)))

    lines = editor.render(20)
    assert len(lines) == 9  # indicator + 7 content lines + bottom border
    assert strip_ansi(lines[0]).startswith("─── ↑ 13 more")
    assert strip_ansi(lines[1]).rstrip() == "line 13"
    assert strip_ansi(lines[-2]).rstrip() == "line 19"

    for _ in range(7):
        editor.handle_input(UP)

    lines = editor.render(20)
    assert strip_ansi(lines[0]).startswith("─── ↑ 12 more")
    assert strip_ansi(lines[1]).rstrip() == "line 12"


def test_page_scroll_moves_cursor_by_page():
    editor = make_editor(rows=24)
    editor.set_text("\n".join(f"line {i}" for i in range(20)))

    editor.handle_input("\x1b[5~")  # PageUp
    assert cursor(editor) == {"line": 12, "col": 7}


# ----------------------------------------------------------------------
# History
# ----------------------------------------------------------------------


def test_history_up_down_navigation():
    editor = make_editor()
    editor.add_to_history("first")
    editor.add_to_history("second")
    editor.add_to_history("third")

    assert [press_text(editor, UP) for _ in range(4)] == [
        "third",
        "second",
        "first",
        "first",
    ]
    assert [press_text(editor, DOWN) for _ in range(3)] == [
        "second",
        "third",
        "",
    ]


def press_text(editor: Editor, data: str) -> str:
    editor.handle_input(data)
    return editor.get_text()


def test_history_restores_draft_and_cursor():
    editor = make_editor()
    editor.add_to_history("prompt")
    editor.set_text("draft")
    editor.handle_input(LEFT)
    editor.handle_input(LEFT)

    editor.handle_input(UP)
    assert editor.get_text() == "draft"
    assert cursor(editor) == {"line": 0, "col": 0}

    editor.handle_input(UP)
    assert editor.get_text() == "prompt"

    editor.handle_input(DOWN)
    assert editor.get_text() == "draft"
    assert cursor(editor) == {"line": 0, "col": 0}


def test_history_cursor_placements():
    editor = make_editor()
    editor.add_to_history("older entry")
    editor.add_to_history("line1\nline2\nline3")

    editor.handle_input(UP)
    assert editor.get_text() == "line1\nline2\nline3"
    assert cursor(editor) == {"line": 0, "col": 0}

    editor.handle_input(UP)
    editor.handle_input(DOWN)
    assert cursor(editor) == {"line": 2, "col": 5}


def test_history_dedup_and_limit():
    editor = make_editor()
    editor.add_to_history("same")
    editor.add_to_history("same")
    editor.handle_input(UP)
    assert editor.get_text() == "same"
    editor.handle_input(UP)
    assert editor.get_text() == "same"

    editor = make_editor()
    editor.add_to_history("first")
    editor.add_to_history("second")
    editor.add_to_history("first")
    assert [press_text(editor, UP) for _ in range(3)] == [
        "first",
        "second",
        "first",
    ]

    editor = make_editor()
    for i in range(105):
        editor.add_to_history(f"prompt {i}")
    for _ in range(100):
        editor.handle_input(UP)
    assert editor.get_text() == "prompt 5"
    editor.handle_input(UP)
    assert editor.get_text() == "prompt 5"


def test_history_not_used_when_cursor_can_move():
    editor = make_editor()
    editor.add_to_history("history item")
    editor.set_text("line1\nline2")

    editor.handle_input(UP)
    type_text(editor, "X")
    assert editor.get_text() == "line1X\nline2"


# ----------------------------------------------------------------------
# Undo
# ----------------------------------------------------------------------


def test_undo_does_nothing_when_stack_is_empty():
    editor = make_editor()
    editor.handle_input(UNDO)
    assert editor.get_text() == ""


def test_undo_coalesces_word_characters():
    editor = make_editor()
    type_text(editor, "hello world")

    editor.handle_input(UNDO)
    assert editor.get_text() == "hello"
    editor.handle_input(UNDO)
    assert editor.get_text() == ""


def test_undo_spaces_one_at_a_time():
    editor = make_editor()
    type_text(editor, "hello  ")

    assert [press_text(editor, UNDO) for _ in range(3)] == ["hello ", "hello", ""]


def test_undo_newline_and_backspace():
    editor = make_editor()
    type_text(editor, "hello")
    editor.handle_input("\n")
    type_text(editor, "world")

    assert [press_text(editor, UNDO) for _ in range(2)] == ["hello\n", "hello"]

    editor = make_editor()
    type_text(editor, "hello")
    editor.handle_input(BACKSPACE)
    assert editor.get_text() == "hell"
    editor.handle_input(UNDO)
    assert editor.get_text() == "hello"


def test_undo_word_delete_and_yank():
    editor = make_editor()
    type_text(editor, "hello world")
    editor.handle_input(CTRL_W)
    assert editor.get_text() == "hello "
    editor.handle_input(UNDO)
    assert editor.get_text() == "hello world"

    editor = make_editor()
    editor.set_text("hello ")
    editor.handle_input(CTRL_W)
    assert editor.get_text() == ""
    editor.handle_input(CTRL_Y)
    assert editor.get_text() == "hello "
    editor.handle_input(UNDO)
    assert editor.get_text() == ""


def test_undo_paste_and_set_text():
    editor = make_editor()
    editor.set_text("hello world")
    editor.handle_input(CTRL_A)
    for _ in range(5):
        editor.handle_input(RIGHT)

    editor.handle_input(f"{PASTE_START}beep boop{PASTE_END}")
    assert editor.get_text() == "hellobeep boop world"
    editor.handle_input(UNDO)
    assert editor.get_text() == "hello world"

    editor.set_text("")
    editor.handle_input(UNDO)
    assert editor.get_text() == "hello world"


def test_undo_exits_history_browsing():
    editor = make_editor()
    editor.add_to_history("hello")
    type_text(editor, "world")
    editor.handle_input(CTRL_W)
    editor.handle_input(UP)
    assert editor.get_text() == "hello"

    editor.handle_input(UNDO)
    assert editor.get_text() == ""
    editor.handle_input(UNDO)
    assert editor.get_text() == "world"


def test_noop_deletes_do_not_push_undo_snapshots():
    editor = make_editor()
    type_text(editor, "hello")
    editor.handle_input(CTRL_W)
    editor.handle_input(CTRL_W)
    editor.handle_input(CTRL_W)
    editor.handle_input(UNDO)
    assert editor.get_text() == "hello"


def test_cursor_movement_starts_new_undo_unit():
    editor = make_editor()
    type_text(editor, "hello world")
    for _ in range(5):
        editor.handle_input(LEFT)
    type_text(editor, "lol")
    assert editor.get_text() == "hello lolworld"

    editor.handle_input(UNDO)
    assert editor.get_text() == "hello world"


# ----------------------------------------------------------------------
# Kill ring
# ----------------------------------------------------------------------


def test_yank_pop_cycles_through_kill_ring():
    editor = make_editor()
    for word in ("first", "second", "third"):
        editor.set_text(word)
        editor.handle_input(CTRL_W)
    assert editor.get_text() == ""

    assert press_text(editor, CTRL_Y) == "third"
    assert press_text(editor, ALT_Y) == "second"
    assert press_text(editor, ALT_Y) == "first"
    assert press_text(editor, ALT_Y) == "third"


def test_yank_ignored_with_empty_kill_ring():
    editor = make_editor()
    editor.set_text("test")
    editor.handle_input(CTRL_Y)
    assert editor.get_text() == "test"


def test_consecutive_word_deletes_accumulate():
    editor = make_editor()
    editor.set_text("one two three")
    editor.handle_input(CTRL_W)
    editor.handle_input(CTRL_W)
    editor.handle_input(CTRL_W)
    assert editor.get_text() == ""
    editor.handle_input(CTRL_Y)
    assert editor.get_text() == "one two three"


def test_ctrl_k_and_ctrl_u_save_to_kill_ring():
    editor = make_editor()
    editor.set_text("hello world")
    editor.handle_input(CTRL_A)
    for _ in range(6):
        editor.handle_input(RIGHT)

    editor.handle_input(CTRL_K)
    assert editor.get_text() == "hello "
    editor.handle_input(CTRL_Y)
    assert editor.get_text() == "hello world"

    editor.handle_input(CTRL_A)
    for _ in range(6):
        editor.handle_input(RIGHT)
    editor.handle_input(CTRL_U)
    assert editor.get_text() == "world"
    editor.handle_input(CTRL_Y)
    assert editor.get_text() == "hello world"


# ----------------------------------------------------------------------
# Paste markers
# ----------------------------------------------------------------------


def test_large_paste_is_folded_into_marker():
    editor = make_editor()
    paste_marker(editor)

    assert editor.get_text() == "[paste #1 +20 lines]"
    assert is_paste_marker(editor.get_text())
    assert editor.get_expanded_text() == "\n".join(f"line{i}" for i in range(20))


def test_small_paste_is_inserted_literally():
    editor = make_editor()
    editor.handle_input(f"{PASTE_START}a\nb{PASTE_END}")
    assert editor.get_text() == "a\nb"


def test_paste_marker_moves_atomically_with_arrows():
    editor = make_editor()
    editor.handle_input("A")
    paste_marker(editor)
    editor.handle_input("B")
    marker_len = len("[paste #1 +20 lines]")

    editor.handle_input(CTRL_A)
    assert cursor(editor) == {"line": 0, "col": 0}

    editor.handle_input(RIGHT)
    assert cursor(editor) == {"line": 0, "col": 1}
    editor.handle_input(RIGHT)
    assert cursor(editor) == {"line": 0, "col": 1 + marker_len}
    editor.handle_input(RIGHT)
    assert cursor(editor) == {"line": 0, "col": 2 + marker_len}

    editor.handle_input(LEFT)
    assert cursor(editor) == {"line": 0, "col": 1 + marker_len}
    editor.handle_input(LEFT)
    assert cursor(editor) == {"line": 0, "col": 1}


def test_paste_marker_deleted_atomically():
    editor = make_editor()
    editor.handle_input("A")
    paste_marker(editor)
    editor.handle_input("B")

    editor.handle_input(CTRL_A)
    editor.handle_input(RIGHT)
    editor.handle_input(RIGHT)
    editor.handle_input(BACKSPACE)
    assert editor.get_text() == "AB"
    assert cursor(editor) == {"line": 0, "col": 1}

    editor = make_editor()
    editor.handle_input("A")
    paste_marker(editor)
    editor.handle_input("B")
    editor.handle_input(CTRL_A)
    editor.handle_input(RIGHT)
    editor.handle_input(DELETE)
    assert editor.get_text() == "AB"
    assert cursor(editor) == {"line": 0, "col": 1}


def test_paste_marker_is_one_word_unit():
    editor = make_editor()
    editor.handle_input("X")
    editor.handle_input(" ")
    paste_marker(editor)
    editor.handle_input(" ")
    editor.handle_input("Y")
    marker_len = len("[paste #1 +20 lines]")

    editor.handle_input(CTRL_A)
    editor.handle_input("\x1b[1;5C")
    assert cursor(editor) == {"line": 0, "col": 1}
    editor.handle_input("\x1b[1;5C")
    assert cursor(editor) == {"line": 0, "col": 2 + marker_len}


def test_multiple_paste_markers_are_independent():
    editor = make_editor()
    paste_marker(editor)
    editor.handle_input(" ")
    paste_marker(editor)

    assert editor.get_text() == "[paste #1 +20 lines] [paste #2 +20 lines]"
    editor.handle_input(CTRL_A)
    editor.handle_input(RIGHT)
    assert cursor(editor) == {"line": 0, "col": 20}


def test_typed_marker_text_is_not_atomic():
    editor = make_editor()
    fake = "[paste #99 +5 lines]"
    type_text(editor, fake)
    assert editor.get_text() == fake

    editor.handle_input(CTRL_A)
    editor.handle_input(RIGHT)
    assert cursor(editor) == {"line": 0, "col": 1}


def test_paste_marker_narrower_than_terminal_renders_safely():
    editor = make_editor()
    paste_marker(editor, line_count=47)

    for line in editor.render(8):
        assert visible_width(line) <= 8


# ----------------------------------------------------------------------
# Submit, callbacks and interface
# ----------------------------------------------------------------------


def test_submit_callback_expands_markers_and_resets():
    editor = make_editor()
    submitted: list[str] = []
    changes: list[str] = []
    editor.set_on_submit(submitted.append)
    editor.on_change = changes.append

    paste_marker(editor)
    editor.handle_input("\r")

    assert submitted == ["\n".join(f"line{i}" for i in range(20))]
    assert editor.get_text() == ""
    assert changes[-1] == ""

    editor.handle_input(UNDO)
    assert editor.get_text() == ""


def test_submit_trims_surrounding_whitespace():
    editor = make_editor()
    submitted: list[str] = []
    editor.set_on_submit(submitted.append)
    type_text(editor, "  hi  ")
    editor.handle_input("\r")
    assert submitted == ["hi"]


def test_disable_submit_blocks_enter():
    editor = make_editor()
    submitted: list[str] = []
    editor.set_on_submit(submitted.append)
    editor.disable_submit = True
    type_text(editor, "hi")
    editor.handle_input("\r")
    assert submitted == []
    assert editor.get_text() == "hi"


def test_backslash_enter_inserts_newline():
    editor = make_editor()
    type_text(editor, "\\")
    assert editor.get_text() == "\\"
    editor.handle_input("\r")
    assert editor.get_text() == "\n"


def test_ctrl_c_is_ignored_by_editor():
    editor = make_editor()
    type_text(editor, "abc")
    editor.handle_input("\x03")
    assert editor.get_text() == "abc"


def test_escape_and_tab_do_not_modify_text():
    editor = make_editor()
    type_text(editor, "abc")
    editor.handle_input("\x1b")
    editor.handle_input("\t")
    assert editor.get_text() == "abc"


def test_sticky_column_through_short_lines():
    editor = make_editor()
    editor.set_text("abcdefgh\nab\nabcdefgh")

    editor.handle_input(UP)
    assert cursor(editor) == {"line": 1, "col": 2}
    editor.handle_input(UP)
    assert cursor(editor) == {"line": 0, "col": 8}
    editor.handle_input(DOWN)
    assert cursor(editor) == {"line": 1, "col": 2}


def test_editor_implements_editor_component_interface():
    editor = make_editor()
    assert isinstance(editor, EditorComponent)
    for name in (
        "get_text",
        "set_text",
        "handle_input",
        "add_to_history",
        "insert_text_at_cursor",
        "get_expanded_text",
        "set_padding_x",
        "set_autocomplete_max_visible",
        "render",
        "invalidate",
    ):
        assert callable(getattr(editor, name))
    assert editor.border_color("x") == "x"
    assert editor.wants_key_release is False


def test_insert_text_at_cursor_is_atomic_undo():
    editor = make_editor()
    editor.set_text("hello world")
    editor.handle_input(CTRL_A)
    for _ in range(5):
        editor.handle_input(RIGHT)

    editor.insert_text_at_cursor("line1\nline2\nline3")
    assert editor.get_text() == "helloline1\nline2\nline3 world"
    assert cursor(editor) == {"line": 2, "col": 5}

    editor.handle_input(UNDO)
    assert editor.get_text() == "hello world"


def test_render_does_not_recurse_on_wide_grapheme_at_narrow_width():
    editor = make_editor()
    editor.set_text("日本")
    # A grapheme wider than the terminal cannot be split; render must return.
    assert editor.render(1)


def test_sticky_column_snaps_to_paste_marker_start():
    editor = make_editor()
    editor.set_text("12345678901234567890\n\nhello ")
    editor.handle_input(f"{PASTE_START}{'x' * 2000}{PASTE_END}")
    editor.render(80)

    editor.handle_input(UP)
    editor.handle_input(UP)
    editor.handle_input(CTRL_A)
    for _ in range(10):
        editor.handle_input(RIGHT)
    assert cursor(editor) == {"line": 0, "col": 10}

    editor.handle_input(DOWN)
    assert cursor(editor) == {"line": 1, "col": 0}

    # Sticky column 10 falls inside the marker (starts at col 6): snap to it.
    editor.handle_input(DOWN)
    assert cursor(editor) == {"line": 2, "col": 6}


def test_submit_large_paste_literally():
    editor = make_editor()
    submitted: list[str] = []
    editor.set_on_submit(submitted.append)
    pasted = "\n".join(
        [*(f"line {i}" for i in range(1, 11)), "tokens $1 $2 $& $$ $` $' end"]
    )

    editor.handle_input(f"{PASTE_START}{pasted}{PASTE_END}")
    editor.handle_input("\r")

    assert submitted == [pasted]

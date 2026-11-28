import ui.tui


def test_import_has_cursor_marker():
    assert ui.tui.CURSOR_MARKER == "\x1b_pi:c\x07"

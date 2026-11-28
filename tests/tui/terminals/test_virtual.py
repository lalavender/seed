import asyncio

from ui.tui.terminals.virtual import VirtualTerminal


def test_start_enables_bracketed_paste():
    terminal = VirtualTerminal()
    terminal.start(lambda data: None, lambda: None)
    assert "\x1b[?2004h" in terminal.output


def test_send_input_calls_handler():
    terminal = VirtualTerminal()
    received: list[str] = []
    terminal.start(received.append, lambda: None)
    terminal.send_input("a")
    assert received == ["a"]


def test_write_appends_output_and_screen():
    terminal = VirtualTerminal(20, 5)
    terminal.start(lambda data: None, lambda: None)
    terminal.write("hello")
    assert terminal.output.endswith("hello")
    assert terminal.get_viewport()[0].rstrip() == "hello"


def test_resize_updates_dimensions_and_calls_handler():
    terminal = VirtualTerminal()
    calls: list[bool] = []
    terminal.start(lambda data: None, lambda: calls.append(True))
    terminal.resize(100, 30)
    assert terminal.columns == 100
    assert terminal.rows == 30
    assert calls == [True]


def test_cursor_sequences():
    terminal = VirtualTerminal()
    terminal.hide_cursor()
    terminal.show_cursor()
    terminal.move_by(2)
    terminal.move_by(-3)
    terminal.clear_line()
    terminal.clear_from_cursor()
    terminal.clear_screen()
    assert (
        terminal.output == "\x1b[?25l\x1b[?25h\x1b[2B\x1b[3A\x1b[K\x1b[J\x1b[2J\x1b[H"
    )


def test_stop_disables_bracketed_paste_and_clears_handlers():
    terminal = VirtualTerminal()
    received: list[str] = []
    terminal.start(received.append, lambda: None)
    terminal.stop()
    assert "\x1b[?2004l" in terminal.output
    terminal.send_input("a")
    assert received == []


def test_kitty_protocol_active_for_testing():
    assert VirtualTerminal().kitty_protocol_active is True


def test_drain_input_is_async_noop():
    terminal = VirtualTerminal()
    asyncio.run(terminal.drain_input())


def test_cursor_position():
    terminal = VirtualTerminal(20, 5)
    terminal.write("abc")
    assert terminal.get_cursor_position().x == 3
    assert terminal.get_cursor_position().y == 0

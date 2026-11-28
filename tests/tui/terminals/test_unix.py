import asyncio
import fcntl
import os
import pty
import struct
import termios
import time

from ui.tui.terminals.unix import UnixTerminal


def wait_for(predicate, timeout=1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_write_and_cursor_sequences_use_output_fd():
    master, slave = pty.openpty()
    try:
        terminal = UnixTerminal(input_fd=slave, output_fd=slave)
        terminal.write("hello")
        assert os.read(master, 100) == b"hello"

        terminal.move_by(2)
        terminal.move_by(-3)
        terminal.hide_cursor()
        terminal.show_cursor()
        terminal.clear_line()
        terminal.clear_from_cursor()
        terminal.clear_screen()
        assert os.read(master, 200) == (
            b"\x1b[2B\x1b[3A\x1b[?25l\x1b[?25h\x1b[K\x1b[J\x1b[2J\x1b[H"
        )
    finally:
        os.close(master)
        os.close(slave)


def test_columns_and_rows_from_pty():
    master, slave = pty.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        terminal = UnixTerminal(input_fd=slave, output_fd=slave)
        assert terminal.columns == 100
        assert terminal.rows == 30
    finally:
        os.close(master)
        os.close(slave)


def test_start_reads_input_and_stop_restores_raw_mode():
    master, slave = pty.openpty()
    try:
        before = termios.tcgetattr(slave)
        received: list[str] = []
        resized: list[bool] = []
        terminal = UnixTerminal(input_fd=slave, output_fd=slave)
        terminal.start(received.append, lambda: resized.append(True))
        os.write(master, b"abc")
        assert wait_for(lambda: "".join(received) == "abc")
        # Drain pending output so ``TCSADRAIN`` does not block on a pty whose
        # master is not being read.
        os.read(master, 100)
        terminal.stop()
        after = termios.tcgetattr(slave)
        # The pty driver may leave PENDIN set after switching modes; it is
        # kernel bookkeeping rather than saved terminal state.
        pendin = getattr(termios, "PENDIN", 0)
        assert [v & ~pendin if i == 3 else v for i, v in enumerate(after[:6])] == [
            v & ~pendin if i == 3 else v for i, v in enumerate(before[:6])
        ]
        assert resized
        os.write(master, b"x")
        time.sleep(0.05)
        assert "x" not in "".join(received)
    finally:
        os.close(master)
        os.close(slave)


def test_stop_is_idempotent():
    master, slave = pty.openpty()
    try:
        terminal = UnixTerminal(input_fd=slave, output_fd=slave)
        terminal.stop()
        terminal.stop()
    finally:
        os.close(master)
        os.close(slave)


def test_set_title_and_progress_sequences():
    master, slave = pty.openpty()
    try:
        terminal = UnixTerminal(input_fd=slave, output_fd=slave)
        terminal.set_title("seed")
        terminal.set_progress(True)
        terminal.set_progress(False)
        output = os.read(master, 200)
        assert b"\x1b]0;seed\x07" in output
        assert b"\x1b]9;4;3\x07" in output
        assert b"\x1b]9;4;0;\x07" in output
    finally:
        os.close(master)
        os.close(slave)


def test_drain_input_returns():
    master, slave = pty.openpty()
    try:
        terminal = UnixTerminal(input_fd=slave, output_fd=slave)
        terminal.start(lambda data: None, lambda: None)
        os.write(master, b"abc")
        asyncio.run(terminal.drain_input(100, 20))
        os.read(master, 100)
        terminal.stop()
    finally:
        os.close(master)
        os.close(slave)


def test_start_enables_and_stop_disables_mouse_reporting(monkeypatch):
    monkeypatch.setenv("SEED_TUI_MOUSE", "1")
    master, slave = pty.openpty()
    try:
        terminal = UnixTerminal(input_fd=slave, output_fd=slave)
        terminal.start(lambda data: None, lambda: None)
        output = os.read(master, 4096)
        assert b"\x1b[?1000h\x1b[?1006h" in output
        terminal.stop()
        output = os.read(master, 4096)
        assert b"\x1b[?1006l\x1b[?1000l" in output
    finally:
        os.close(master)
        os.close(slave)


def test_split_escape_sequence_is_forwarded_once():
    master, slave = pty.openpty()
    try:
        received: list[str] = []
        terminal = UnixTerminal(input_fd=slave, output_fd=slave)
        terminal.start(received.append, lambda: None)
        os.write(master, b"\x1b[")
        time.sleep(0.003)
        os.write(master, b"A")
        assert wait_for(lambda: received == ["\x1b[A"])
        os.read(master, 4096)
        terminal.stop()
    finally:
        os.close(master)
        os.close(slave)


def test_mouse_reporting_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("SEED_TUI_MOUSE", raising=False)
    master, slave = pty.openpty()
    try:
        terminal = UnixTerminal(input_fd=slave, output_fd=slave)
        terminal.start(lambda data: None, lambda: None)
        output = os.read(master, 4096)
        assert b"\x1b[?1000h" not in output
        terminal.stop()
        output = os.read(master, 4096)
        assert b"\x1b[?1006l" not in output
    finally:
        os.close(master)
        os.close(slave)


def test_kitty_protocol_negotiation_response():
    master, slave = pty.openpty()
    try:
        received: list[str] = []
        terminal = UnixTerminal(input_fd=slave, output_fd=slave)
        terminal.start(received.append, lambda: None)
        os.write(master, b"\x1b[?7u")
        assert wait_for(lambda: terminal.kitty_protocol_active)
        assert received == []
        os.read(master, 4096)
        terminal.stop()
    finally:
        os.close(master)
        os.close(slave)


def test_device_attributes_falls_back_to_modify_other_keys():
    master, slave = pty.openpty()
    try:
        terminal = UnixTerminal(input_fd=slave, output_fd=slave)
        terminal.start(lambda data: None, lambda: None)
        os.read(master, 4096)
        os.write(master, b"\x1b[?1;2c")
        assert wait_for(lambda: terminal.modify_other_keys_active)
        output = os.read(master, 4096)
        assert b"\x1b[>4;2m" in output
        terminal.stop()
    finally:
        os.close(master)
        os.close(slave)

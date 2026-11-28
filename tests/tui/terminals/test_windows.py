"""Tests for the Windows terminal guard rails (non-Windows hosts)."""

import os

import pytest

from ui.tui.terminals.windows import WindowsTerminal


@pytest.mark.skipif(
    os.name == "nt", reason="Windows console path is not exercised here"
)
def test_start_requires_windows():
    terminal = WindowsTerminal()
    with pytest.raises(RuntimeError):
        terminal.start(lambda data: None, lambda: None)


def test_import_and_basic_sequences():
    terminal = WindowsTerminal()
    assert terminal.columns > 0
    assert terminal.rows > 0
    assert terminal.kitty_protocol_active is False
    terminal.set_title("seed")
    terminal.set_progress(False)

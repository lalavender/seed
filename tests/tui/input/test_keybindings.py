"""."""

from collections.abc import Iterator

import pytest

from ui.tui.input.keybindings import (
    TUI_KEYBINDINGS,
    KeybindingsManager,
    get_keybindings,
    set_keybindings,
)
from ui.tui.input.keys import set_kitty_protocol_active


@pytest.fixture(autouse=True)
def _reset_kitty_state() -> Iterator[None]:
    set_kitty_protocol_active(False)
    yield
    set_kitty_protocol_active(False)


def test_binds_ctrl_j_as_default_newline_alias() -> None:
    keybindings = KeybindingsManager(TUI_KEYBINDINGS)

    assert keybindings.get_keys("tui.input.newLine") == ["shift+enter", "ctrl+j"]
    assert keybindings.matches("\n", "tui.input.newLine") is True
    assert keybindings.matches("\x1b[106;5u", "tui.input.newLine") is True


def test_does_not_evict_selector_confirm_when_input_submit_is_rebound() -> None:
    keybindings = KeybindingsManager(
        TUI_KEYBINDINGS,
        {"tui.input.submit": ["enter", "ctrl+enter"]},
    )

    assert keybindings.get_keys("tui.input.submit") == ["enter", "ctrl+enter"]
    assert keybindings.get_keys("tui.select.confirm") == ["enter"]


def test_does_not_evict_cursor_bindings_when_another_action_reuses_key() -> None:
    keybindings = KeybindingsManager(
        TUI_KEYBINDINGS,
        {"tui.select.up": ["up", "ctrl+p"]},
    )

    assert keybindings.get_keys("tui.select.up") == ["up", "ctrl+p"]
    assert keybindings.get_keys("tui.editor.cursorUp") == ["up"]


def test_reports_direct_user_binding_conflicts_without_evicting_defaults() -> None:
    keybindings = KeybindingsManager(
        TUI_KEYBINDINGS,
        {
            "tui.input.submit": "ctrl+x",
            "tui.select.confirm": "ctrl+x",
        },
    )

    conflicts = keybindings.get_conflicts()
    assert [(conflict.key, conflict.keybindings) for conflict in conflicts] == [
        ("ctrl+x", ["tui.input.submit", "tui.select.confirm"])
    ]
    assert keybindings.get_keys("tui.editor.cursorLeft") == ["left", "ctrl+b"]


def test_user_bindings_can_be_replaced_and_resolved() -> None:
    keybindings = KeybindingsManager(TUI_KEYBINDINGS)
    keybindings.set_user_bindings({"tui.input.submit": "ctrl+s"})

    assert keybindings.get_user_bindings() == {"tui.input.submit": "ctrl+s"}
    assert keybindings.get_keys("tui.input.submit") == ["ctrl+s"]
    assert keybindings.get_conflicts() == []

    resolved = keybindings.get_resolved_bindings()
    assert resolved["tui.input.submit"] == "ctrl+s"
    assert resolved["tui.editor.cursorLeft"] == ["left", "ctrl+b"]


def test_global_keybindings_can_be_replaced() -> None:
    manager = KeybindingsManager(TUI_KEYBINDINGS)
    set_keybindings(manager)
    assert get_keybindings() is manager

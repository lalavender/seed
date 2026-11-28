"""."""

from collections.abc import Iterator

import pytest

from ui.tui.input.keys import (
    Key,
    decode_kitty_printable,
    decode_printable_key,
    is_key_release,
    is_key_repeat,
    matches_key,
    parse_key,
    set_kitty_protocol_active,
)


@pytest.fixture(autouse=True)
def _reset_kitty_state() -> Iterator[None]:
    set_kitty_protocol_active(False)
    yield
    set_kitty_protocol_active(False)


# ---------------------------------------------------------------------------
# matchesKey: Kitty protocol with alternate keys (non-Latin layouts)
# ---------------------------------------------------------------------------


def test_matches_ctrl_c_with_cyrillic_codepoint_and_base_layout() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[1089::99;5u", "ctrl+c") is True


def test_matches_ctrl_d_with_cyrillic_codepoint_and_base_layout() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[1074::100;5u", "ctrl+d") is True


def test_matches_ctrl_z_with_cyrillic_codepoint_and_base_layout() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[1103::122;5u", "ctrl+z") is True


def test_matches_ctrl_shift_p_with_base_layout() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[1079::112;6u", "ctrl+shift+p") is True


def test_matches_direct_codepoint_without_base_layout() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[99;5u", "ctrl+c") is True


def test_matches_super_modified_kitty_bindings() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[107;9u", "super+k") is True
    assert matches_key("\x1b[13;9u", "super+enter") is True
    assert matches_key("\x1b[107;13u", Key.ctrl_super("k")) is True
    assert matches_key("\x1b[107;13u", "ctrl+super+k") is True
    assert matches_key("\x1b[107;14u", "ctrl+shift+super+k") is True
    assert matches_key("\x1b[107;13u", "super+k") is False
    assert parse_key("\x1b[107;9u") == "super+k"
    assert parse_key("\x1b[13;9u") == "super+enter"
    assert parse_key("\x1b[107;13u") == "ctrl+super+k"
    assert parse_key("\x1b[107;14u") == "shift+ctrl+super+k"


def test_matches_digit_bindings_via_kitty_csi_u() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[49u", "1") is True
    assert matches_key("\x1b[49;5u", "ctrl+1") is True
    assert matches_key("\x1b[49;5u", "ctrl+2") is False
    assert parse_key("\x1b[49u") == "1"
    assert parse_key("\x1b[49;5u") == "ctrl+1"


def test_normalizes_kitty_keypad_functional_keys() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[57400u", "1") is True
    assert matches_key("\x1b[57410u", "/") is True
    assert matches_key("\x1b[57417u", "left") is True
    assert matches_key("\x1b[57426u", "delete") is True
    assert parse_key("\x1b[57399u") == "0"
    assert parse_key("\x1b[57409u") == "."
    assert parse_key("\x1b[57413u") == "+"
    assert parse_key("\x1b[57416u") == ","
    assert parse_key("\x1b[57417u") == "left"
    assert parse_key("\x1b[57418u") == "right"
    assert parse_key("\x1b[57419u") == "up"
    assert parse_key("\x1b[57420u") == "down"
    assert parse_key("\x1b[57421u") == "pageUp"
    assert parse_key("\x1b[57422u") == "pageDown"
    assert parse_key("\x1b[57423u") == "home"
    assert parse_key("\x1b[57424u") == "end"
    assert parse_key("\x1b[57425u") == "insert"
    assert parse_key("\x1b[57426u") == "delete"


def test_handles_shifted_key_in_kitty_format() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[99:67:99;2u", "shift+c") is True


def test_handles_event_type_in_kitty_format() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[1089::99;5:3u", "ctrl+c") is True


def test_handles_full_kitty_format() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[1089:1057:99;6:2u", "ctrl+shift+c") is True


def test_prefers_codepoint_for_latin_letters_over_base_layout() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[107::118;5u", "ctrl+k") is True
    assert matches_key("\x1b[107::118;5u", "ctrl+v") is False


def test_prefers_codepoint_for_symbol_keys_over_base_layout() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[47::91;5u", "ctrl+/") is True
    assert matches_key("\x1b[47::91;5u", "ctrl+[") is False


def test_does_not_match_wrong_key_with_base_layout() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[1089::99;5u", "ctrl+d") is False


def test_does_not_match_wrong_modifiers_with_base_layout() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[1089::99;5u", "ctrl+shift+c") is False


# ---------------------------------------------------------------------------
# matchesKey: modifyOtherKeys matching
# ---------------------------------------------------------------------------


def test_matches_modify_other_keys_ctrl_c() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1b[27;5;99~", "ctrl+c") is True
    assert parse_key("\x1b[27;5;99~") == "ctrl+c"


def test_matches_modify_other_keys_ctrl_d() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1b[27;5;100~", "ctrl+d") is True
    assert parse_key("\x1b[27;5;100~") == "ctrl+d"


def test_matches_modify_other_keys_ctrl_z() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1b[27;5;122~", "ctrl+z") is True
    assert parse_key("\x1b[27;5;122~") == "ctrl+z"


def test_matches_modify_other_keys_enter_variants() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1b[27;5;13~", "ctrl+enter") is True
    assert matches_key("\x1b[27;2;13~", "shift+enter") is True
    assert matches_key("\x1b[27;3;13~", "alt+enter") is True
    assert parse_key("\x1b[27;5;13~") == "ctrl+enter"
    assert parse_key("\x1b[27;2;13~") == "shift+enter"
    assert parse_key("\x1b[27;3;13~") == "alt+enter"


def test_matches_modify_other_keys_tab_variants() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1b[27;2;9~", "shift+tab") is True
    assert matches_key("\x1b[27;5;9~", "ctrl+tab") is True
    assert matches_key("\x1b[27;3;9~", "alt+tab") is True
    assert parse_key("\x1b[27;2;9~") == "shift+tab"
    assert parse_key("\x1b[27;5;9~") == "ctrl+tab"
    assert parse_key("\x1b[27;3;9~") == "alt+tab"


def test_matches_modify_other_keys_backspace_variants() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1b[27;1;127~", "backspace") is True
    assert matches_key("\x1b[27;5;127~", "ctrl+backspace") is True
    assert matches_key("\x1b[27;3;127~", "alt+backspace") is True
    assert parse_key("\x1b[27;1;127~") == "backspace"
    assert parse_key("\x1b[27;5;127~") == "ctrl+backspace"
    assert parse_key("\x1b[27;3;127~") == "alt+backspace"


def test_matches_modify_other_keys_escape() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1b[27;1;27~", "escape") is True
    assert parse_key("\x1b[27;1;27~") == "escape"


def test_matches_modify_other_keys_space_variants() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1b[27;1;32~", "space") is True
    assert matches_key("\x1b[27;5;32~", "ctrl+space") is True
    assert parse_key("\x1b[27;1;32~") == "space"
    assert parse_key("\x1b[27;5;32~") == "ctrl+space"


def test_matches_modify_other_keys_symbol_combos() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1b[27;5;47~", "ctrl+/") is True
    assert parse_key("\x1b[27;5;47~") == "ctrl+/"


def test_matches_modify_other_keys_digit_combos() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1b[27;5;49~", "ctrl+1") is True
    assert matches_key("\x1b[27;2;49~", "shift+1") is True
    assert parse_key("\x1b[27;5;49~") == "ctrl+1"
    assert parse_key("\x1b[27;2;49~") == "shift+1"


def test_matches_modify_other_keys_shifted_uppercase_letters() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1b[27;2;69~", "shift+e") is True
    assert matches_key("\x1b[27;6;69~", "ctrl+shift+e") is True
    assert parse_key("\x1b[27;2;69~") == "shift+e"
    assert parse_key("\x1b[27;6;69~") == "shift+ctrl+e"


def test_matches_ctrl_alt_letter_via_csi_u_when_kitty_inactive() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1b[104;7u", "ctrl+alt+h") is True
    assert parse_key("\x1b[104;7u") == "ctrl+alt+h"


def test_matches_ctrl_alt_letter_via_modify_other_keys() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1b[27;7;104~", "ctrl+alt+h") is True
    assert parse_key("\x1b[27;7;104~") == "ctrl+alt+h"


# ---------------------------------------------------------------------------
# matchesKey: legacy key matching
# ---------------------------------------------------------------------------


def test_matches_legacy_ctrl_c() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x03", "ctrl+c") is True


def test_matches_legacy_ctrl_d() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x04", "ctrl+d") is True


def test_matches_escape_key() -> None:
    assert matches_key("\x1b", "escape") is True


def test_matches_legacy_linefeed_as_enter() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\n", "enter") is True
    assert parse_key("\n") == "enter"


def test_treats_linefeed_as_shift_enter_when_kitty_active() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\n", "shift+enter") is True
    assert matches_key("\n", "enter") is False
    assert parse_key("\n") == "shift+enter"


def test_parses_ctrl_space() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x00", "ctrl+space") is True
    assert parse_key("\x00") == "ctrl+space"


def test_matches_legacy_ctrl_symbol() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1c", "ctrl+\\") is True
    assert parse_key("\x1c") == "ctrl+\\"
    assert matches_key("\x1d", "ctrl+]") is True
    assert parse_key("\x1d") == "ctrl+]"
    assert matches_key("\x1f", "ctrl+_") is True
    assert matches_key("\x1f", "ctrl+-") is True
    assert parse_key("\x1f") == "ctrl+-"


def test_matches_legacy_ctrl_alt_symbol() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1b\x1b", "ctrl+alt+[") is True
    assert parse_key("\x1b\x1b") == "ctrl+alt+["
    assert matches_key("\x1b\x1c", "ctrl+alt+\\") is True
    assert parse_key("\x1b\x1c") == "ctrl+alt+\\"
    assert matches_key("\x1b\x1d", "ctrl+alt+]") is True
    assert parse_key("\x1b\x1d") == "ctrl+alt+]"
    assert matches_key("\x1b\x1f", "ctrl+alt+_") is True
    assert matches_key("\x1b\x1f", "ctrl+alt+-") is True
    assert parse_key("\x1b\x1f") == "ctrl+alt+-"


def test_treats_raw_0x08_as_plain_backspace_outside_windows_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_kitty_protocol_active(False)
    monkeypatch.delenv("WT_SESSION", raising=False)
    assert matches_key("\x7f", "backspace") is True
    assert matches_key("\x7f", "ctrl+backspace") is False
    assert parse_key("\x7f") == "backspace"
    assert matches_key("\x08", "backspace") is True
    assert matches_key("\x08", "ctrl+backspace") is False
    assert parse_key("\x08") == "backspace"
    assert matches_key("\x08", "ctrl+h") is True


def test_treats_raw_0x08_as_ctrl_backspace_in_local_windows_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_kitty_protocol_active(False)
    monkeypatch.setenv("WT_SESSION", "test-session")
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.delenv("SSH_CLIENT", raising=False)
    monkeypatch.delenv("SSH_TTY", raising=False)
    assert matches_key("\x08", "ctrl+backspace") is True
    assert matches_key("\x08", "backspace") is False
    assert parse_key("\x08") == "ctrl+backspace"
    assert matches_key("\x08", "ctrl+h") is True


def test_treats_raw_0x08_as_plain_backspace_in_windows_terminal_over_ssh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_kitty_protocol_active(False)
    monkeypatch.setenv("WT_SESSION", "test-session")
    monkeypatch.setenv("SSH_CONNECTION", "1 2 3 4")
    monkeypatch.setenv("SSH_CLIENT", "1 2 3")
    monkeypatch.setenv("SSH_TTY", "/dev/pts/1")
    assert matches_key("\x08", "ctrl+backspace") is False
    assert matches_key("\x08", "backspace") is True
    assert parse_key("\x08") == "backspace"
    assert matches_key("\x08", "ctrl+h") is True


def test_parses_legacy_alt_prefixed_sequences_when_kitty_inactive() -> None:
    set_kitty_protocol_active(False)
    assert matches_key("\x1b ", "alt+space") is True
    assert parse_key("\x1b ") == "alt+space"
    assert matches_key("\x1b\b", "alt+backspace") is True
    assert parse_key("\x1b\b") == "alt+backspace"
    assert matches_key("\x1b\x03", "ctrl+alt+c") is True
    assert parse_key("\x1b\x03") == "ctrl+alt+c"
    assert matches_key("\x1bB", "alt+left") is True
    assert parse_key("\x1bB") == "alt+left"
    assert matches_key("\x1bF", "alt+right") is True
    assert parse_key("\x1bF") == "alt+right"
    assert matches_key("\x1ba", "alt+a") is True
    assert parse_key("\x1ba") == "alt+a"
    assert matches_key("\x1b1", "alt+1") is True
    assert parse_key("\x1b1") == "alt+1"
    assert matches_key("\x1by", "alt+y") is True
    assert parse_key("\x1by") == "alt+y"
    assert matches_key("\x1bz", "alt+z") is True
    assert parse_key("\x1bz") == "alt+z"

    set_kitty_protocol_active(True)
    assert matches_key("\x1b ", "alt+space") is False
    assert parse_key("\x1b ") is None
    assert matches_key("\x1b\b", "alt+backspace") is True
    assert parse_key("\x1b\b") == "alt+backspace"
    assert matches_key("\x1b\x03", "ctrl+alt+c") is False
    assert parse_key("\x1b\x03") is None
    assert matches_key("\x1bB", "alt+left") is False
    assert parse_key("\x1bB") is None
    assert matches_key("\x1bF", "alt+right") is False
    assert parse_key("\x1bF") is None
    assert matches_key("\x1ba", "alt+a") is False
    assert parse_key("\x1ba") is None
    assert matches_key("\x1b1", "alt+1") is False
    assert parse_key("\x1b1") is None
    assert matches_key("\x1by", "alt+y") is False
    assert parse_key("\x1by") is None


def test_matches_arrow_keys() -> None:
    assert matches_key("\x1b[A", "up") is True
    assert matches_key("\x1b[B", "down") is True
    assert matches_key("\x1b[C", "right") is True
    assert matches_key("\x1b[D", "left") is True


def test_matches_ss3_arrows_and_home_end() -> None:
    assert matches_key("\x1bOA", "up") is True
    assert matches_key("\x1bOB", "down") is True
    assert matches_key("\x1bOC", "right") is True
    assert matches_key("\x1bOD", "left") is True
    assert matches_key("\x1bOH", "home") is True
    assert matches_key("\x1bOF", "end") is True


def test_matches_legacy_function_keys_and_clear() -> None:
    assert matches_key("\x1bOP", "f1") is True
    assert matches_key("\x1b[24~", "f12") is True
    assert matches_key("\x1b[E", "clear") is True


def test_matches_alt_arrows() -> None:
    assert matches_key("\x1bp", "alt+up") is True
    assert matches_key("\x1bp", "up") is False


def test_matches_rxvt_modifier_sequences() -> None:
    assert matches_key("\x1b[a", "shift+up") is True
    assert matches_key("\x1bOa", "ctrl+up") is True
    assert matches_key("\x1b[2$", "shift+insert") is True
    assert matches_key("\x1b[2^", "ctrl+insert") is True
    assert matches_key("\x1b[7$", "shift+home") is True


# ---------------------------------------------------------------------------
# Key event type inspection
# ---------------------------------------------------------------------------


def test_detects_key_release() -> None:
    assert is_key_release("\x1b[97;1:3u") is True
    assert is_key_release("\x1b[3;1:3~") is True
    assert is_key_release("\x1b[1;1:3A") is True
    assert is_key_release("\x1b[97;1:1u") is False
    assert is_key_release("\x1b[200~90:62:3F:A5\x1b[201~") is False


def test_detects_key_repeat() -> None:
    assert is_key_repeat("\x1b[97;1:2u") is True
    assert is_key_repeat("\x1b[3;1:2~") is True
    assert is_key_repeat("\x1b[97;1:1u") is False
    assert is_key_repeat("\x1b[200~90:62:2F:A5\x1b[201~") is False


# ---------------------------------------------------------------------------
# decodeKittyPrintable
# ---------------------------------------------------------------------------


def test_decodes_kitty_keypad_functional_keys_to_printable_characters() -> None:
    assert decode_kitty_printable("\x1b[57399u") == "0"
    assert decode_kitty_printable("\x1b[57400u") == "1"
    assert decode_kitty_printable("\x1b[57409u") == "."
    assert decode_kitty_printable("\x1b[57410u") == "/"
    assert decode_kitty_printable("\x1b[57411u") == "*"
    assert decode_kitty_printable("\x1b[57412u") == "-"
    assert decode_kitty_printable("\x1b[57413u") == "+"
    assert decode_kitty_printable("\x1b[57415u") == "="
    assert decode_kitty_printable("\x1b[57416u") == ","
    assert decode_kitty_printable("\x1b[57417u") is None


# ---------------------------------------------------------------------------
# decodePrintableKey
# ---------------------------------------------------------------------------


def test_decodes_printable_modify_other_keys_sequences() -> None:
    assert decode_printable_key("\x1b[27;2;69~") == "E"
    assert decode_printable_key("\x1b[27;2;196~") == "Ä"
    assert decode_printable_key("\x1b[27;2;32~") == " "
    assert decode_printable_key("\x1b[27;2;13~") is None
    assert decode_printable_key("\x1b[27;6;69~") is None


# ---------------------------------------------------------------------------
# parseKey: Kitty protocol with alternate keys
# ---------------------------------------------------------------------------


def test_parse_key_returns_latin_name_with_base_layout_key() -> None:
    set_kitty_protocol_active(True)
    assert parse_key("\x1b[1089::99;5u") == "ctrl+c"


def test_parse_key_prefers_codepoint_for_latin_letters() -> None:
    set_kitty_protocol_active(True)
    assert parse_key("\x1b[107::118;5u") == "ctrl+k"


def test_parse_key_prefers_codepoint_for_symbol_keys() -> None:
    set_kitty_protocol_active(True)
    assert parse_key("\x1b[47::91;5u") == "ctrl+/"


def test_parse_key_returns_name_from_codepoint_without_base_layout() -> None:
    set_kitty_protocol_active(True)
    assert parse_key("\x1b[99;5u") == "ctrl+c"


def test_parse_key_parses_shifted_uppercase_csi_u_letters() -> None:
    set_kitty_protocol_active(True)
    assert matches_key("\x1b[69;2u", "shift+e") is True
    assert parse_key("\x1b[69;2u") == "shift+e"


def test_parse_key_ignores_kitty_csi_u_with_unsupported_modifiers() -> None:
    set_kitty_protocol_active(True)
    assert parse_key("\x1b[99;17u") is None


# ---------------------------------------------------------------------------
# parseKey: legacy key parsing
# ---------------------------------------------------------------------------


def test_parse_key_parses_legacy_ctrl_letter() -> None:
    set_kitty_protocol_active(False)
    assert parse_key("\x03") == "ctrl+c"
    assert parse_key("\x04") == "ctrl+d"


def test_parse_key_parses_special_keys() -> None:
    assert parse_key("\x1b") == "escape"
    assert parse_key("\t") == "tab"
    assert parse_key("\r") == "enter"
    assert parse_key("\n") == "enter"
    assert parse_key("\x00") == "ctrl+space"
    assert parse_key(" ") == "space"
    assert parse_key("1") == "1"
    assert matches_key("1", "1") is True


def test_parse_key_parses_arrow_keys() -> None:
    assert parse_key("\x1b[A") == "up"
    assert parse_key("\x1b[B") == "down"
    assert parse_key("\x1b[C") == "right"
    assert parse_key("\x1b[D") == "left"


def test_parse_key_parses_ss3_arrows_and_home_end() -> None:
    assert parse_key("\x1bOA") == "up"
    assert parse_key("\x1bOB") == "down"
    assert parse_key("\x1bOC") == "right"
    assert parse_key("\x1bOD") == "left"
    assert parse_key("\x1bOH") == "home"
    assert parse_key("\x1bOF") == "end"


def test_parse_key_parses_legacy_function_and_modifier_sequences() -> None:
    assert parse_key("\x1bOP") == "f1"
    assert parse_key("\x1b[24~") == "f12"
    assert parse_key("\x1b[E") == "clear"
    assert parse_key("\x1b[2^") == "ctrl+insert"
    assert parse_key("\x1bp") == "alt+up"


def test_parse_key_parses_double_bracket_page_up() -> None:
    assert parse_key("\x1b[[5~") == "pageUp"


def test_matches_apple_terminal_shift_enter_sequence() -> None:
    # UnixTerminal rewrites Return to this CSI-u sequence when Shift is held.
    assert matches_key("\x1b[13;2u", "shift+enter") is True
    assert parse_key("\x1b[13;2u") == "shift+enter"
    assert matches_key("\x1b[57414;2u", "shift+enter") is True

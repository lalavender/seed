"""OSC 7501 程序状态的序列化。"""

from coding_agent.modes.interactive.program_status import format_program_status


def test_status_sequence_contains_state_and_app() -> None:
    sequence = format_program_status("working", "demo")

    assert sequence.startswith("\x1b]7501;")
    assert sequence.endswith("\x1b\\")
    assert "state=working" in sequence
    assert "app=seed" in sequence


def test_state_name_is_validated() -> None:
    try:
        format_program_status("unknown")
    except ValueError:
        return
    raise AssertionError("unknown state should be rejected")

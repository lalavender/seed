"""OSC 7577 恢复序列。"""

import base64

from coding_agent.modes.interactive.program_resume import format_program_resume


def test_resume_sequence_encodes_argv_and_mac() -> None:
    sequence = format_program_resume(["seed", "--session", "abc"], "token")

    assert sequence.startswith("\x1b]7577;")
    assert sequence.endswith("\x1b\\")
    assert "argv=" in sequence
    assert base64.b64encode(b"seed").decode() in sequence
    assert ":mac=" in sequence

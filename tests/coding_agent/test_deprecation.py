"""``warn_deprecation`` 的去重与输出位置测试。"""

import pytest

from coding_agent.utils.deprecation import (
    clear_deprecation_warnings_for_tests,
    warn_deprecation,
)


@pytest.fixture(autouse=True)
def _reset_warnings() -> None:
    """每个测试从干净的去重状态开始。"""
    clear_deprecation_warnings_for_tests()


def _lines(captured: pytest.CaptureFixture[str]) -> list[str]:
    return [line for line in captured.err.splitlines() if line]


def test_same_message_is_printed_once(capsys: pytest.CaptureFixture[str]) -> None:
    warn_deprecation("old flag")
    warn_deprecation("old flag")
    warn_deprecation("old flag")

    lines = _lines(capsys.readouterr())
    assert len(lines) == 1


def test_distinct_messages_each_print_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    warn_deprecation("first")
    warn_deprecation("second")
    warn_deprecation("first")

    lines = _lines(capsys.readouterr())
    assert len(lines) == 2


def test_clear_allows_the_same_message_again(
    capsys: pytest.CaptureFixture[str],
) -> None:
    warn_deprecation("repeatable")
    clear_deprecation_warnings_for_tests()
    warn_deprecation("repeatable")

    lines = _lines(capsys.readouterr())
    assert len(lines) == 2


def test_warning_goes_to_stderr_with_prefix(
    capsys: pytest.CaptureFixture[str],
) -> None:
    warn_deprecation("legacy option")

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Deprecation warning: legacy option" in captured.err

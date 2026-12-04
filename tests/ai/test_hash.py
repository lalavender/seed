"""Checks for the stable short hash."""

from ai.utils.text import short_hash


def test_is_deterministic_and_distinct() -> None:
    assert short_hash("") == short_hash("")
    assert short_hash("abc") == short_hash("abc")
    assert short_hash("abc") != short_hash("abd")
    assert short_hash("\ud800") == short_hash("\ud800")
    assert len(short_hash("a" * 1_000_000)) == 16


def test_long_input_is_stable() -> None:
    assert short_hash("a" * 100_000) == short_hash("a" * 100_000)

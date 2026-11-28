"""Smoke tests for native modifier detection."""

from ui.tui.input import native_modifiers


def test_returns_bool_for_known_modifier() -> None:
    assert isinstance(native_modifiers.is_native_modifier_pressed("shift"), bool)


def test_returns_false_for_unknown_modifier() -> None:
    assert native_modifiers.is_native_modifier_pressed("bogus") is False


def test_returns_false_when_native_helper_is_unavailable(
    monkeypatch,
) -> None:
    monkeypatch.setattr(native_modifiers, "_helper_loaded", True)
    monkeypatch.setattr(native_modifiers, "_helper", None)
    assert native_modifiers.is_native_modifier_pressed("shift") is False

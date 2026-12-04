"""Checks for composed abort signals."""

import pytest

from ai.utils.abort import AbortController, AbortError, AbortSignal


def test_any_propagates_first_abort_reason() -> None:
    first = AbortController()
    second = AbortController()
    combined = AbortSignal.any([first.signal, second.signal])

    first.abort("stopped")

    assert combined.aborted
    assert combined.reason == "stopped"
    assert not second.signal.aborted
    with pytest.raises(AbortError, match="stopped"):
        combined.throw_if_aborted()


def test_any_detaches_from_sources_after_abort() -> None:
    first = AbortController()
    second = AbortController()
    combined = AbortSignal.any([first.signal, second.signal])

    first.abort()

    assert combined.aborted
    # 未中止的源 signal 不能继续持有已废弃的组合 signal。
    assert second.signal._listeners == []
    assert first.signal._listeners == []


def test_any_does_not_attach_to_remaining_sources_when_already_aborted() -> None:
    first = AbortController()
    second = AbortController()
    first.abort()

    combined = AbortSignal.any([first.signal, second.signal])

    assert combined.aborted
    assert second.signal._listeners == []


def test_any_without_sources_is_not_aborted() -> None:
    combined = AbortSignal.any([])

    assert not combined.aborted
    combined.throw_if_aborted()

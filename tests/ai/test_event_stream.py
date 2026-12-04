"""Checks for the generic event stream."""

import asyncio

import pytest

from ai.utils.streaming import EventStream


def test_result_without_final_result_fails_instead_of_hanging() -> None:
    stream: EventStream[int, int] = EventStream(lambda event: False, lambda event: 0)
    stream.end()

    with pytest.raises(RuntimeError, match="ended without a result"):
        asyncio.run(stream.result())


def test_result_is_delivered_once() -> None:
    stream: EventStream[int, int] = EventStream(lambda event: True, lambda event: event)
    stream.push(7)

    assert asyncio.run(stream.result()) == 7
    assert asyncio.run(stream.result()) == 7

"""输出边距设置。"""

from coding_agent.core.settings import SettingsManager
from coding_agent.modes.interactive.output_layout import (
    get_output_pad,
    set_output_pad,
)


def test_output_pad_round_trip_and_clamp() -> None:
    manager = SettingsManager.in_memory()
    manager.set_output_pad(2)
    assert manager.get_output_pad() == 2

    set_output_pad(1)
    assert get_output_pad() == 1

    set_output_pad(9)
    assert get_output_pad() == 2

"""会话分享目的地的读写。"""

from coding_agent.core.settings import SettingsManager


def test_share_destination_defaults_to_auto() -> None:
    assert SettingsManager.in_memory().get_session_share_destination() == "auto"


def test_share_destination_round_trip() -> None:
    manager = SettingsManager.in_memory()

    manager.set_session_share_destination("radius")
    assert manager.get_session_share_destination() == "radius"

    manager.set_session_share_destination("gist")
    assert manager.get_session_share_destination() == "gist"

"""通知开关的读写。"""

import pytest

from coding_agent.core.settings import NOTICE_KEYS, SettingsManager


def test_notices_default_to_off() -> None:
    manager = SettingsManager.in_memory()

    assert manager.get_notices() == dict.fromkeys(NOTICE_KEYS, False)


def test_notices_can_be_enabled_individually() -> None:
    manager = SettingsManager.in_memory()

    manager.set_notice("cacheMisses", True)

    assert manager.get_notice("cacheMisses") is True
    assert manager.get_notice("cacheWarming") is False


def test_unknown_notice_is_rejected() -> None:
    manager = SettingsManager.in_memory()

    with pytest.raises(ValueError):
        manager.set_notice("unknown", True)


def test_quiet_startup_header_mode() -> None:
    manager = SettingsManager.in_memory()

    manager.set_quiet_startup("header")
    assert manager.get_quiet_startup_mode() == "header"
    assert manager.get_quiet_startup() is True

    manager.set_quiet_startup(False)
    assert manager.get_quiet_startup_mode() == "off"
    assert manager.get_quiet_startup() is False


def test_cache_warming_mode_round_trip() -> None:
    manager = SettingsManager.in_memory()

    assert manager.get_cache_warming() == "idle"
    manager.set_cache_warming("off")
    assert manager.get_cache_warming() == "off"

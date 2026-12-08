"""缓存保温判定。"""

from ai.utils.cache_warming import should_warm_cache

MODEL = {"promptCache": {"short": 300}}


def test_warms_near_lifetime_when_cost_is_worth_it() -> None:
    assert should_warm_cache(MODEL, 260, 0.06) is True


def test_skips_early_idle() -> None:
    assert should_warm_cache(MODEL, 30, 0.06) is False


def test_skips_when_savings_are_below_threshold() -> None:
    assert should_warm_cache(MODEL, 260, 0.01) is False


def test_skips_models_without_cache_lifetime() -> None:
    assert should_warm_cache({}, 260, 1.0) is False


def test_skips_beyond_idle_window() -> None:
    assert should_warm_cache(MODEL, 4000, 1.0) is False

"""OpenRouter key 级模型列表的解析。"""

from ai.providers.openrouter_models import parse_openrouter_user_models


def test_parses_data_array() -> None:
    payload = {"data": [{"id": "openai/gpt-5"}, {"id": "anthropic/claude"}]}

    assert [model["id"] for model in parse_openrouter_user_models(payload)] == [
        "openai/gpt-5",
        "anthropic/claude",
    ]


def test_ignores_malformed_payload() -> None:
    assert parse_openrouter_user_models(None) == []
    assert parse_openrouter_user_models({"data": "nope"}) == []
    assert parse_openrouter_user_models({"data": [1, {"id": "ok"}]}) == [{"id": "ok"}]


def test_model_from_openrouter_shape() -> None:
    from ai.providers.openrouter_models import model_from_openrouter

    model = model_from_openrouter(
        {
            "id": "openai/gpt-5",
            "name": "GPT-5",
            "reasoning": True,
            "limit": {"context": 100000, "output": 8192},
            "cost": {"input": 1, "output": 2, "cache_read": 0.1},
            "modalities": {"input": ["text", "image", "pdf"]},
        }
    )

    assert model["id"] == "openai/gpt-5"
    assert model["provider"] == "openrouter"
    assert model["input"] == ["text", "image"]
    assert model["contextWindow"] == 100000
    assert model["maxTokens"] == 8192


def test_cache_round_trip(tmp_path) -> None:
    from ai.providers.openrouter_models import (
        cache_openrouter_models,
        load_cached_openrouter_models,
    )

    path = tmp_path / "models.json"
    cache_openrouter_models([{"id": "x"}], str(path))

    assert load_cached_openrouter_models(str(path)) == [{"id": "x"}]

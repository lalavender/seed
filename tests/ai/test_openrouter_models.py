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

"""."""

from ui.tui.text.fuzzy import fuzzy_filter, fuzzy_match


def test_empty_query_matches_everything_with_score_zero():
    result = fuzzy_match("", "anything")
    assert result.matches is True
    assert result.score == 0


def test_query_longer_than_text_does_not_match():
    result = fuzzy_match("longquery", "short")
    assert result.matches is False


def test_exact_match_has_good_score():
    result = fuzzy_match("test", "test")
    assert result.matches is True
    assert result.score < 0  # Negative from consecutive and boundary bonuses.


def test_characters_must_appear_in_order():
    assert fuzzy_match("abc", "aXbXc").matches is True
    assert fuzzy_match("abc", "cba").matches is False


def test_case_insensitive_matching():
    assert fuzzy_match("ABC", "abc").matches is True
    assert fuzzy_match("abc", "ABC").matches is True


def test_consecutive_matches_score_better_than_scattered_matches():
    consecutive = fuzzy_match("foo", "foobar")
    scattered = fuzzy_match("foo", "f_o_o_bar")

    assert consecutive.matches is True
    assert scattered.matches is True
    assert consecutive.score < scattered.score


def test_word_boundary_matches_score_better():
    atBoundary = fuzzy_match("fb", "foo-bar")
    notAtBoundary = fuzzy_match("fb", "afbx")

    assert atBoundary.matches is True
    assert notAtBoundary.matches is True
    assert atBoundary.score < notAtBoundary.score


def test_matches_swapped_alpha_numeric_tokens():
    result = fuzzy_match("codex52", "gpt-5.2-codex")
    assert result.matches is True


def test_empty_query_returns_all_items_unchanged():
    items = ["apple", "banana", "cherry"]
    assert fuzzy_filter(items, "", lambda item: item) == items


def test_filters_out_non_matching_items():
    items = ["apple", "banana", "cherry"]
    result = fuzzy_filter(items, "an", lambda item: item)

    assert "banana" in result
    assert "apple" not in result
    assert "cherry" not in result


def test_sorts_results_by_match_quality():
    result = fuzzy_filter(["a_p_p", "app", "application"], "app", lambda item: item)

    # "app" is the exact consecutive match at the start.
    assert result[0] == "app"


def test_prioritizes_exact_matches_over_longer_prefix_matches():
    result = fuzzy_filter(["clone", "cl"], "cl", lambda item: item)
    assert result == ["cl", "clone"]


def test_works_with_custom_get_text_function():
    items = [
        {"name": "foo", "id": 1},
        {"name": "bar", "id": 2},
        {"name": "foobar", "id": 3},
    ]
    result = fuzzy_filter(items, "foo", lambda item: item["name"])

    assert len(result) == 2
    assert {item["name"] for item in result} == {"foo", "foobar"}


def test_matches_slash_separated_provider_model_queries_against_reordered_text():
    item = {"id": "gpt-5.5", "provider": "openai-codex"}
    result = fuzzy_filter(
        [item],
        "openai-codex/gpt-5.5",
        lambda model: f"{model['id']} {model['provider']}",
    )

    assert result == [item]


def test_whitespace_separated_tokens_must_all_match():
    items = ["alpha beta", "alpha", "beta"]
    result = fuzzy_filter(items, "alpha beta", lambda item: item)

    assert result == ["alpha beta"]

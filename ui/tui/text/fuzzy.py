"""Fuzzy matching and ranking helpers."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

_WORD_BOUNDARY = re.compile(r"[\s\-_./:]")
_ALPHA_THEN_DIGITS = re.compile(r"^([a-z]+)([0-9]+)$")
_DIGITS_THEN_ALPHA = re.compile(r"^([0-9]+)([a-z]+)$")
_TOKEN_SEPARATOR = re.compile(r"[\s/]+")


@dataclass(frozen=True)
class FuzzyMatch:
    """Result of a fuzzy match. Lower scores are better."""

    matches: bool
    score: float


def _match_query(normalized_query: str, text_lower: str) -> FuzzyMatch:
    if not normalized_query:
        return FuzzyMatch(matches=True, score=0)

    if len(normalized_query) > len(text_lower):
        return FuzzyMatch(matches=False, score=0)

    query_index = 0
    score = 0.0
    last_match_index = -1
    consecutive_matches = 0

    for i, character in enumerate(text_lower):
        if query_index >= len(normalized_query):
            break
        if character != normalized_query[query_index]:
            continue

        is_word_boundary = i == 0 or _WORD_BOUNDARY.match(text_lower[i - 1]) is not None

        # Reward consecutive matches.
        if last_match_index == i - 1:
            consecutive_matches += 1
            score -= consecutive_matches * 5
        else:
            consecutive_matches = 0
            # Penalize gaps.
            if last_match_index >= 0:
                score += (i - last_match_index - 1) * 2

        # Reward word boundary matches.
        if is_word_boundary:
            score -= 10

        # Slight penalty for later matches.
        score += i * 0.1

        last_match_index = i
        query_index += 1

    if query_index < len(normalized_query):
        return FuzzyMatch(matches=False, score=0)

    if normalized_query == text_lower:
        score -= 100

    return FuzzyMatch(matches=True, score=score)


def fuzzy_match(query: str, text: str) -> FuzzyMatch:
    """Match ``query`` against ``text``; all query characters must appear in order."""
    query_lower = query.lower()
    text_lower = text.lower()

    primary_match = _match_query(query_lower, text_lower)
    if primary_match.matches:
        return primary_match

    alpha_numeric_match = _ALPHA_THEN_DIGITS.match(query_lower)
    numeric_alpha_match = _DIGITS_THEN_ALPHA.match(query_lower)
    if alpha_numeric_match is not None:
        swapped_query = alpha_numeric_match.group(2) + alpha_numeric_match.group(1)
    elif numeric_alpha_match is not None:
        swapped_query = numeric_alpha_match.group(2) + numeric_alpha_match.group(1)
    else:
        swapped_query = ""

    if not swapped_query:
        return primary_match

    swapped_match = _match_query(swapped_query, text_lower)
    if not swapped_match.matches:
        return primary_match

    return FuzzyMatch(matches=True, score=swapped_match.score + 5)


def fuzzy_filter[T](
    items: Sequence[T], query: str, get_text: Callable[[T], str]
) -> list[T]:
    """Filter and sort ``items`` by fuzzy match quality, best matches first.

    Whitespace- and slash-separated query tokens must all match the item text.
    """
    if not query.strip():
        return list(items)

    tokens = [token for token in _TOKEN_SEPARATOR.split(query.strip()) if token]
    if not tokens:
        return list(items)

    results: list[tuple[T, float]] = []
    for item in items:
        text = get_text(item)
        total_score = 0.0
        for token in tokens:
            token_match = fuzzy_match(token, text)
            if not token_match.matches:
                break
            total_score += token_match.score
        else:
            results.append((item, total_score))

    results.sort(key=lambda result: result[1])
    return [item for item, _score in results]

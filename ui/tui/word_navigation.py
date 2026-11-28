"""Word navigation.

``Intl.Segmenter`` word segmentation is approximated with Unicode word runs:
letters, numbers, marks and ``_`` form word-like segments, whitespace forms
whitespace segments, and every other grapheme forms a punctuation segment.
"""

import re
from collections.abc import Callable, Iterable

import regex

from .text.graphemes import graphemes

PUNCTUATION_REGEX = re.compile(r"[(){}[\]<>.,;:'\"!?+\-=*/\\|&%^$#@~`]")
_WORD_CHAR = regex.compile(r"[\p{L}\p{N}\p{M}_]")

Segment = tuple[str, bool]


def is_whitespace_char(char: str) -> bool:
    """Return whether ``char`` is whitespace."""
    return bool(char) and char.isspace()


def is_punctuation_char(char: str) -> bool:
    """Return whether ``char`` is in the punctuation set."""
    return PUNCTUATION_REGEX.fullmatch(char) is not None


def _is_word_like(segment: str) -> bool:
    return bool(segment) and _WORD_CHAR.match(segment[0]) is not None


def _segments(text: str) -> list[Segment]:
    result: list[Segment] = []
    current = ""
    current_kind = ""
    for cluster in graphemes(text):
        if not cluster:
            continue
        if cluster.isspace():
            kind = "space"
        elif _is_word_like(cluster):
            kind = "word"
        else:
            kind = "punct"
        if not current:
            current = cluster
            current_kind = kind
            continue
        if kind != current_kind:
            result.append((current, current_kind == "word"))
            current = cluster
            current_kind = kind
            continue
        current += cluster
    if current:
        result.append((current, current_kind == "word"))
    return result


def find_word_backward(
    text: str,
    cursor: int,
    segment: Callable[[str], Iterable[Segment]] | None = None,
    is_atomic_segment: Callable[[str], bool] | None = None,
) -> int:
    """Return the cursor position after the previous word boundary."""
    if cursor <= 0:
        return 0

    text_before = text[:cursor]
    segments = (
        list(segment(text_before)) if segment is not None else _segments(text_before)
    )
    is_atomic = is_atomic_segment
    new_cursor = cursor

    while (
        segments
        and not (is_atomic and is_atomic(segments[-1][0]))
        and is_whitespace_char(segments[-1][0])
    ):
        new_cursor -= len(segments.pop()[0])

    if not segments:
        return new_cursor

    last_segment, is_word_like = segments[-1]

    if is_atomic and is_atomic(last_segment):
        new_cursor -= len(last_segment)
    elif is_word_like:
        matches = list(PUNCTUATION_REGEX.finditer(last_segment))
        if not matches:
            new_cursor -= len(last_segment)
        else:
            last_match = matches[-1]
            new_cursor -= len(last_segment) - last_match.end()
    else:
        while (
            segments
            and not (is_atomic and is_atomic(segments[-1][0]))
            and not segments[-1][1]
            and not is_whitespace_char(segments[-1][0])
        ):
            new_cursor -= len(segments.pop()[0])

    return new_cursor


def find_word_forward(
    text: str,
    cursor: int,
    segment: Callable[[str], Iterable[Segment]] | None = None,
    is_atomic_segment: Callable[[str], bool] | None = None,
) -> int:
    """Return the cursor position after the next word boundary."""
    if cursor >= len(text):
        return len(text)

    text_after = text[cursor:]
    segments = (
        list(segment(text_after)) if segment is not None else _segments(text_after)
    )
    is_atomic = is_atomic_segment
    index = 0
    new_cursor = cursor

    while (
        index < len(segments)
        and not (is_atomic and is_atomic(segments[index][0]))
        and is_whitespace_char(segments[index][0])
    ):
        new_cursor += len(segments[index][0])
        index += 1

    if index >= len(segments):
        return new_cursor

    segment_text, is_word_like = segments[index]
    if is_atomic and is_atomic(segment_text):
        new_cursor += len(segment_text)
    elif is_word_like:
        match = PUNCTUATION_REGEX.search(segment_text)
        new_cursor += match.start() if match is not None else len(segment_text)
    else:
        while (
            index < len(segments)
            and not (is_atomic and is_atomic(segments[index][0]))
            and not segments[index][1]
            and not is_whitespace_char(segments[index][0])
        ):
            new_cursor += len(segments[index][0])
            index += 1

    return new_cursor

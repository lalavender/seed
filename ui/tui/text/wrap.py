"""ANSI-aware wrapping.

Only word wrapping is performed here: no padding and no background colors.
Every returned line is at most ``width`` visible columns. Active SGR/OSC 8
state is carried across line breaks and literal newlines.
"""

import re
from collections.abc import Callable

from .ansi import (
    AnsiCodeTracker,
    extract_ansi_code,
    update_tracker_from_text,
)
from .graphemes import graphemes, is_cjk_break
from .width import is_printable_ascii, visible_width

_PLAIN_ASCII_TOKENS = re.compile(r" +|[^ ]+")


def split_into_tokens_with_ansi(text: str) -> list[str]:
    """Split text into space/word/CJK tokens while keeping ANSI attached."""
    if is_printable_ascii(text):
        return _PLAIN_ASCII_TOKENS.findall(text)

    tokens: list[str] = []
    current = ""
    pending_ansi = ""
    current_kind: str | None = None

    def flush_current() -> None:
        nonlocal current, current_kind
        if current:
            tokens.append(current)
            current = ""
            current_kind = None

    index = 0
    while index < len(text):
        ansi = extract_ansi_code(text, index)
        if ansi is not None:
            pending_ansi += ansi.code
            index += ansi.length
            continue

        end = index
        while end < len(text) and extract_ansi_code(text, end) is None:
            end += 1

        for segment in graphemes(text[index:end]):
            segment_is_space = segment == " "
            if not segment_is_space and is_cjk_break(segment):
                flush_current()
                token = pending_ansi + segment
                pending_ansi = ""
                tokens.append(token)
                continue

            segment_kind = "space" if segment_is_space else "word"
            if current and current_kind != segment_kind:
                flush_current()

            if pending_ansi:
                current += pending_ansi
                pending_ansi = ""

            current_kind = segment_kind
            current += segment

        index = end

    if pending_ansi:
        if current:
            current += pending_ansi
        elif tokens:
            tokens[-1] += pending_ansi
        else:
            current = pending_ansi

    if current:
        tokens.append(current)
    return tokens


def wrap_text_with_ansi(text: str, width: int) -> list[str]:
    """Word-wrap text, preserving ANSI codes, tabs and literal newlines."""
    if not text:
        return [""]

    result: list[str] = []
    tracker = AnsiCodeTracker()
    for input_line in text.split("\n"):
        prefix = tracker.get_active_codes() if result else ""
        result.extend(wrap_single_line(prefix + input_line, width))
        update_tracker_from_text(input_line, tracker)

    return result or [""]


def wrap_single_line(line: str, width: int) -> list[str]:
    """Wrap one logical line, carrying ANSI state across breaks."""
    if not line:
        return [""]

    if is_printable_ascii(line):
        if len(line) <= width:
            return [line]
        if width > 0:
            return _wrap_plain_ascii_line(line, width)

    if visible_width(line) <= width:
        return [line]

    wrapped: list[str] = []
    tracker = AnsiCodeTracker()
    tokens = split_into_tokens_with_ansi(line)

    current_line = ""
    current_visible_length = 0

    for token in tokens:
        token_visible_length = visible_width(token)
        is_whitespace = token.strip() == ""

        if token_visible_length > width and not is_whitespace:
            if current_line:
                line_end_reset = tracker.get_line_end_reset()
                if line_end_reset:
                    current_line += line_end_reset
                wrapped.append(current_line)
                current_line = ""
                current_visible_length = 0

            broken = break_long_word(token, width, tracker)
            wrapped.extend(broken[:-1])
            current_line = broken[-1]
            current_visible_length = visible_width(current_line)
            continue

        total_needed = current_visible_length + token_visible_length
        if total_needed > width and current_visible_length > 0:
            line_to_wrap = current_line.rstrip()
            line_end_reset = tracker.get_line_end_reset()
            if line_end_reset:
                line_to_wrap += line_end_reset
            wrapped.append(line_to_wrap)
            if is_whitespace:
                current_line = tracker.get_active_codes()
                current_visible_length = 0
            else:
                current_line = tracker.get_active_codes() + token
                current_visible_length = token_visible_length
        else:
            current_line += token
            current_visible_length += token_visible_length

        if "\x1b" in token:
            update_tracker_from_text(token, tracker)

    if current_line:
        wrapped.append(current_line)

    return [line.rstrip() for line in wrapped] if wrapped else [""]


def _wrap_plain_ascii_line(line: str, width: int) -> list[str]:
    """Wrap ASCII without ANSI/grapheme tracking, matching the generic path."""
    wrapped: list[str] = []
    current = ""
    current_width = 0

    for token in _PLAIN_ASCII_TOKENS.findall(line):
        token_width = len(token)
        is_whitespace = token[0] == " "

        if token_width > width and not is_whitespace:
            if current:
                wrapped.append(current.rstrip())
            chunks = [token[i : i + width] for i in range(0, token_width, width)]
            wrapped.extend(chunks[:-1])
            current = chunks[-1]
            current_width = len(current)
            continue

        if current_width + token_width > width and current_width > 0:
            wrapped.append(current.rstrip())
            if is_whitespace:
                current = ""
                current_width = 0
            else:
                current = token
                current_width = token_width
        else:
            current += token
            current_width += token_width

    if current:
        wrapped.append(current)
    return [item.rstrip() for item in wrapped] if wrapped else [""]


def break_long_word(word: str, width: int, tracker: AnsiCodeTracker) -> list[str]:
    """Break a word that is wider than ``width`` at grapheme boundaries."""
    if is_printable_ascii(word) and width > 0:
        return [word[i : i + width] for i in range(0, len(word), width)]

    lines: list[str] = []
    current_line = tracker.get_active_codes()
    current_width = 0

    segments: list[tuple[str, str]] = []
    index = 0
    while index < len(word):
        ansi = extract_ansi_code(word, index)
        if ansi is not None:
            segments.append(("ansi", ansi.code))
            index += ansi.length
            continue

        end = index
        while end < len(word) and extract_ansi_code(word, end) is None:
            end += 1
        segments.extend(("grapheme", segment) for segment in graphemes(word[index:end]))
        index = end

    for kind, value in segments:
        if kind == "ansi":
            current_line += value
            tracker.process(value)
            continue

        if not value:
            continue

        width_of_grapheme = visible_width(value)
        if current_width + width_of_grapheme > width:
            line_end_reset = tracker.get_line_end_reset()
            if line_end_reset:
                current_line += line_end_reset
            lines.append(current_line)
            current_line = tracker.get_active_codes()
            current_width = 0

        current_line += value
        current_width += width_of_grapheme

    if current_line:
        lines.append(current_line)
    return lines or [""]


def apply_background_to_line(line: str, width: int, bg_fn: Callable[[str], str]) -> str:
    """Pad a line to ``width`` visible columns and apply a background."""
    visible_len = visible_width(line)
    padding_needed = max(0, width - visible_len)
    return bg_fn(line + " " * padding_needed)

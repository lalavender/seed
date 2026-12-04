"""Multi-line editor component with wrapping, history, and autocomplete."""

import asyncio
import re
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

import regex

from ..autocomplete import (
    AutocompleteItem,
    AutocompleteSuggestions,
)
from ..text.graphemes import graphemes, is_cjk_break
from ..text.width import visible_width
from ..text.word_navigation import (
    is_whitespace_char,
)
from .select_list import (
    SelectListLayoutOptions,
    SelectListTheme,
)

if TYPE_CHECKING:
    pass

PASTE_START = "\x1b[200~"
PASTE_END = "\x1b[201~"

#: Regex matching paste markers like ``[paste #1 +123 lines]`` or ``[paste #2 1234 chars]``.
PASTE_MARKER_REGEX = re.compile(r"\[paste #(\d+)( (\+\d+ lines|\d+ chars))?\]")

#: Non-global version for single-segment testing.
PASTE_MARKER_SINGLE = re.compile(r"^\[paste #(\d+)( (\+\d+ lines|\d+ chars))?\]$")

#: Mirrors the word-run classification used by ``word_navigation``.
_WORD_LIKE_REGEX = regex.compile(r"[\p{L}\p{N}\p{M}_]")

#: CSS ``\w`` equivalent used by the paste path-prefix rule.
_WORD_CHAR_REGEX = re.compile(r"[A-Za-z0-9_]")

#: tmux popups with ``extended-keys-format=csi-u`` re-encode control bytes.
_CSI_U_CTRL_REGEX = re.compile(r"\x1b\[(\d+);5u")

#: Kitty CSI-u Ctrl+<letter> mappings inside bracketed pastes.
_CTRL_LOWER_START = 97
_CTRL_LOWER_END = 122
_CTRL_UPPER_START = 65
_CTRL_UPPER_END = 90

#: Trigger characters that fire autocomplete at token boundaries by default.
DEFAULT_AUTOCOMPLETE_TRIGGER_CHARACTERS = ["@", "#"]

#: Narrow primary column for slash-command suggestions.
SLASH_COMMAND_SELECT_LIST_LAYOUT = SelectListLayoutOptions(
    min_primary_column_width=12, max_primary_column_width=32
)

#: Debounce window for attachment-style (``@``/``#``) autocomplete.
ATTACHMENT_AUTOCOMPLETE_DEBOUNCE_MS = 20

#: Characters that may move the cursor inside an autocomplete context.
_AUTOCOMPLETE_TYPING_REGEX = re.compile(r"[a-zA-Z0-9.\-_]")

_AUTOCOMPLETE_LOOP_LOCK = threading.Lock()
_autocomplete_loop: asyncio.AbstractEventLoop | None = None


def _ensure_autocomplete_loop() -> asyncio.AbstractEventLoop:
    """Return the shared event loop used to await async autocomplete providers."""
    global _autocomplete_loop
    with _AUTOCOMPLETE_LOOP_LOCK:
        loop = _autocomplete_loop
        if loop is None or loop.is_closed():
            loop = asyncio.new_event_loop()
            thread = threading.Thread(
                target=loop.run_forever, name="seed-tui-autocomplete", daemon=True
            )
            thread.start()
            _autocomplete_loop = loop
        return loop


async def _await_suggestions(
    value: Awaitable[AutocompleteSuggestions | None],
) -> AutocompleteSuggestions | None:
    return await value


def _escape_character_class(value: str) -> str:
    return re.sub(r"[\\^$.*+?()[\]{}|-]", lambda match: "\\" + match.group(0), value)


def _build_trigger_pattern(trigger_characters: list[str]) -> re.Pattern[str]:
    escaped = "".join(_escape_character_class(c) for c in trigger_characters)
    return re.compile(rf"(?:^|[\s])[{escaped}][^\s]*$")


def _build_debounce_pattern(trigger_characters: list[str]) -> re.Pattern[str]:
    escaped_without_at = "".join(
        _escape_character_class(c) for c in trigger_characters if c != "@"
    )
    return re.compile(
        rf'(?:^|[ \t])(?:@(?:"[^"]*|[^\s]*)|[{escaped_without_at}][^\s]*)$'
    )


def _get_best_autocomplete_match_index(
    items: list[AutocompleteItem], prefix: str
) -> int:
    """Return the index of the best matching item for ``prefix`` (-1: none)."""
    if not prefix:
        return -1

    first_prefix_index = -1
    for index, item in enumerate(items):
        if item.value == prefix:
            return index
        if first_prefix_index == -1 and item.value.startswith(prefix):
            first_prefix_index = index
    return first_prefix_index


class _IdentitySelectListTheme:
    """Fallback theme used when ``EditorTheme.select_list`` is not provided."""

    def selected_text(self, text: str) -> str:
        return text

    def description(self, text: str) -> str:
        return text

    def scroll_info(self, text: str) -> str:
        return text

    def no_match(self, text: str) -> str:
        return text


_IDENTITY_SELECT_LIST_THEME: SelectListTheme = cast(
    SelectListTheme, _IdentitySelectListTheme()
)


@dataclass(frozen=True, slots=True)
class TextChunk:
    """A word-wrapped chunk of one logical line."""

    text: str
    start_index: int
    end_index: int


@dataclass(frozen=True, slots=True)
class TextSegment:
    """One segmentation unit: a grapheme, a word run, or a paste marker."""

    segment: str
    index: int


@dataclass(slots=True)
class EditorState:
    """Logical text and cursor position."""

    lines: list[str]
    cursor_line: int
    cursor_col: int


@dataclass(slots=True)
class LayoutLine:
    """One rendered line of the text layout."""

    text: str
    has_cursor: bool
    cursor_pos: int | None = None


@dataclass(slots=True)
class VisualLine:
    """Mapping from a visual (wrapped) line to a logical position."""

    logical_line: int
    start_col: int
    length: int


@dataclass(slots=True)
class EditorTheme:
    """Colors used by the editor."""

    border_color: Callable[[str], str]
    select_list: SelectListTheme | None = None


@dataclass(slots=True)
class EditorOptions:
    """Construction options for :class:`Editor`."""

    padding_x: int | None = None
    autocomplete_max_visible: int | None = None


def is_paste_marker(segment: str) -> bool:
    """Return whether ``segment`` is a paste marker merged by segmentation."""
    return len(segment) >= 10 and PASTE_MARKER_SINGLE.match(segment) is not None


def _literal_replacement(text: str) -> Callable[[re.Match[str]], str]:
    """Return an ``re.sub`` callback that substitutes ``text`` verbatim."""

    def replace(_match: re.Match[str]) -> str:
        return text

    return replace


def _indexed_graphemes(text: str) -> list[TextSegment]:
    segments: list[TextSegment] = []
    index = 0
    for cluster in graphemes(text):
        segments.append(TextSegment(cluster, index))
        index += len(cluster)
    return segments


def segment_with_markers(
    text: str,
    base_segments: list[TextSegment],
    valid_ids: set[int],
) -> list[TextSegment]:
    """Merge graphemes that fall inside paste markers into atomic segments.

    Only markers whose numeric id exists in ``valid_ids`` are merged.
    """
    if not valid_ids or "[paste #" not in text:
        return base_segments

    markers: list[tuple[int, int]] = []
    for match in PASTE_MARKER_REGEX.finditer(text):
        if int(match.group(1)) not in valid_ids:
            continue
        markers.append((match.start(), match.end()))
    if not markers:
        return base_segments

    result: list[TextSegment] = []
    marker_index = 0
    for seg in base_segments:
        while marker_index < len(markers) and markers[marker_index][1] <= seg.index:
            marker_index += 1
        marker = markers[marker_index] if marker_index < len(markers) else None

        if marker is not None and marker[0] <= seg.index < marker[1]:
            if seg.index == marker[0]:
                result.append(TextSegment(text[marker[0] : marker[1]], marker[0]))
        else:
            result.append(seg)
    return result


def _word_segments(segments: list[TextSegment]) -> list[tuple[str, bool]]:
    """Group marker-aware grapheme segments into word/space/punctuation runs.

    CJK word characters form their own runs: ``Intl.Segmenter`` breaks between
    Latin word characters and ideographic/kana/hangul characters, so
    ``"world世界"`` is two words for cursor movement.
    """
    result: list[tuple[str, bool]] = []
    current = ""
    current_kind = ""

    def flush() -> None:
        nonlocal current, current_kind
        if current:
            result.append((current, current_kind in ("word", "cjkw")))
            current = ""
            current_kind = ""

    for seg in segments:
        cluster = seg.segment
        if is_paste_marker(cluster):
            flush()
            result.append((cluster, False))
            continue
        if is_whitespace_char(cluster):
            kind = "space"
        elif _WORD_LIKE_REGEX.match(cluster):
            kind = "cjkw" if is_cjk_break(cluster) else "word"
        else:
            kind = "punct"
        if not current:
            current = cluster
            current_kind = kind
            continue
        if kind != current_kind:
            flush()
            current = cluster
            current_kind = kind
            continue
        current += cluster

    flush()
    return result


def word_wrap_line(
    line: str,
    max_width: int,
    pre_segmented: list[TextSegment] | None = None,
) -> list[TextChunk]:
    """Split a line into word-wrapped chunks of at most ``max_width`` columns."""
    if not line or max_width <= 0:
        return [TextChunk("", 0, 0)]

    line_width = visible_width(line)
    if line_width <= max_width:
        return [TextChunk(line, 0, len(line))]

    chunks: list[TextChunk] = []
    segments = pre_segmented if pre_segmented is not None else _indexed_graphemes(line)

    current_width = 0
    chunk_start = 0

    # Wrap opportunity: the position after the last whitespace before a
    # non-whitespace grapheme, i.e. where a line break is allowed.
    wrap_opp_index = -1
    wrap_opp_width = 0

    for i, seg in enumerate(segments):
        grapheme = seg.segment
        g_width = visible_width(grapheme)
        char_index = seg.index
        is_ws = not is_paste_marker(grapheme) and is_whitespace_char(grapheme)

        if current_width + g_width > max_width:
            if (
                wrap_opp_index >= 0
                and current_width - wrap_opp_width + g_width <= max_width
            ):
                chunks.append(
                    TextChunk(
                        line[chunk_start:wrap_opp_index], chunk_start, wrap_opp_index
                    )
                )
                chunk_start = wrap_opp_index
                current_width -= wrap_opp_width
            elif chunk_start < char_index:
                chunks.append(
                    TextChunk(line[chunk_start:char_index], chunk_start, char_index)
                )
                chunk_start = char_index
                current_width = 0
            wrap_opp_index = -1

        if g_width > max_width:
            # A single atomic segment wider than max_width (e.g. a paste marker
            # in a narrow terminal) is re-wrapped at grapheme granularity.
            # ponytail: a lone grapheme wider than the terminal cannot be split
            # further; keep it as one overflowing chunk instead of recursing.
            if len(_indexed_graphemes(grapheme)) > 1:
                sub_chunks = word_wrap_line(grapheme, max_width)
            else:
                sub_chunks = [TextChunk(grapheme, 0, len(grapheme))]
            chunks.extend(
                TextChunk(
                    sub.text,
                    char_index + sub.start_index,
                    char_index + sub.end_index,
                )
                for sub in sub_chunks[:-1]
            )
            last = sub_chunks[-1]
            chunk_start = char_index + last.start_index
            current_width = visible_width(last.text)
            wrap_opp_index = -1
            continue

        current_width += g_width

        # Record a wrap opportunity: whitespace followed by non-whitespace, or
        # a boundary where either side is CJK (CJK may break between chars).
        next_seg = segments[i + 1] if i + 1 < len(segments) else None
        if (
            is_ws
            and next_seg is not None
            and (
                is_paste_marker(next_seg.segment)
                or not is_whitespace_char(next_seg.segment)
            )
        ):
            wrap_opp_index = next_seg.index
            wrap_opp_width = current_width
        elif (
            not is_ws
            and next_seg is not None
            and not is_whitespace_char(next_seg.segment)
        ):
            is_cjk = not is_paste_marker(grapheme) and is_cjk_break(grapheme)
            next_is_cjk = not is_paste_marker(next_seg.segment) and is_cjk_break(
                next_seg.segment
            )
            if is_cjk or next_is_cjk:
                wrap_opp_index = next_seg.index
                wrap_opp_width = current_width

    chunks.append(TextChunk(line[chunk_start:], chunk_start, len(line)))
    return chunks

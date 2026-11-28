"""Multi-line editor component with wrapping, history, and autocomplete."""

import asyncio
import copy
import inspect
import re
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

import regex

from ..autocomplete import (
    AutocompleteItem,
    AutocompleteOptions,
    AutocompleteProvider,
    AutocompleteSuggestions,
    CancellationToken,
)
from ..component import CURSOR_MARKER, Component, Focusable
from ..input.keybindings import KeybindingsManager, get_keybindings
from ..input.keys import decode_printable_key, matches_key
from ..kill_ring import KillRing, PushOptions
from ..text.graphemes import graphemes, is_cjk_break
from ..text.slice import truncate_to_width
from ..text.width import visible_width
from ..undo_stack import UndoStack
from ..word_navigation import find_word_backward, find_word_forward, is_whitespace_char
from .select_list import (
    SelectItem,
    SelectList,
    SelectListLayoutOptions,
    SelectListTheme,
)

if TYPE_CHECKING:
    from ..tui import TUI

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


class Editor(Component, Focusable):
    """Multi-line text editor with word wrap, history, kill ring and undo."""

    #: Native key-release events stay filtered by the TUI (upstream leaves this
    #: unset, so releases never reach the editor).
    wants_key_release: bool = False

    def __init__(
        self,
        tui: TUI,
        theme: EditorTheme,
        options: EditorOptions | None = None,
    ) -> None:
        """Create an editor bound to ``tui`` with the given theme and options."""
        options = options or EditorOptions()
        self._tui = tui
        self._theme = theme
        self.border_color: Callable[[str], str] = theme.border_color

        padding = options.padding_x if options.padding_x is not None else 0
        self._padding_x = max(0, int(padding))
        max_visible = (
            options.autocomplete_max_visible
            if options.autocomplete_max_visible is not None
            else 5
        )
        self._autocomplete_max_visible = max(3, min(20, int(max_visible)))

        self._state = EditorState(lines=[""], cursor_line=0, cursor_col=0)

        #: Set by the TUI when focus changes.
        self.focused: bool = False

        # Last render width, used for cursor navigation.
        self._last_width: int = 80

        # Vertical scrolling support.
        self._scroll_offset: int = 0

        # Paste tracking for large pastes.
        self._pastes: dict[int, str] = {}
        self._paste_counter: int = 0

        # Bracketed paste mode buffering.
        self._paste_buffer: str = ""
        self._is_in_paste: bool = False

        # Prompt history for up/down navigation.
        self._history: list[str] = []
        self._history_index: int = -1
        self._history_draft: EditorState | None = None

        # Kill ring for Emacs-style kill/yank operations.
        self._kill_ring = KillRing()
        self._last_action: str | None = None

        # Character jump mode.
        self._jump_mode: str | None = None

        # Preferred visual column for vertical cursor movement (sticky column).
        self._preferred_visual_col: int | None = None

        # When the cursor snaps to the start of an atomic segment, this stores
        # the pre-snap cursor column so the next vertical move can resolve it.
        self._snapped_from_cursor_col: int | None = None

        # Undo support.
        self._undo_stack: UndoStack[EditorState] = UndoStack()

        # Autocomplete support.
        self._autocomplete_provider: AutocompleteProvider | None = None
        self._autocomplete_trigger_characters = list(
            DEFAULT_AUTOCOMPLETE_TRIGGER_CHARACTERS
        )
        self._autocomplete_trigger_pattern = _build_trigger_pattern(
            self._autocomplete_trigger_characters
        )
        self._autocomplete_debounce_pattern = _build_debounce_pattern(
            self._autocomplete_trigger_characters
        )
        self._autocomplete_list: SelectList | None = None
        self._autocomplete_state: str | None = None
        self._autocomplete_prefix = ""
        self._autocomplete_signal: CancellationToken | None = None
        self._autocomplete_debounce_timer: threading.Timer | None = None
        self._autocomplete_start_token = 0
        self._autocomplete_request_id = 0
        self._autocomplete_pending: list[Callable[[], None]] = []
        self._autocomplete_pending_lock = threading.Lock()

        self.on_submit: Callable[[str], None] | None = None
        self.on_change: Callable[[str], None] | None = None
        self.disable_submit: bool = False

    # ------------------------------------------------------------------
    # Options and accessors
    # ------------------------------------------------------------------

    def get_padding_x(self) -> int:
        return self._padding_x

    def set_padding_x(self, padding: int) -> None:
        new_padding = max(0, int(padding))
        if self._padding_x != new_padding:
            self._padding_x = new_padding
            self._tui.request_render()

    def get_autocomplete_max_visible(self) -> int:
        return self._autocomplete_max_visible

    def set_autocomplete_max_visible(self, max_visible: int) -> None:
        new_max_visible = max(3, min(20, int(max_visible)))
        if self._autocomplete_max_visible != new_max_visible:
            self._autocomplete_max_visible = new_max_visible
            self._tui.request_render()

    def set_autocomplete_provider(self, provider: AutocompleteProvider) -> None:
        """Install ``provider`` (sync or async) and reset its trigger characters."""
        self.cancel_autocomplete()
        self._autocomplete_provider = provider
        trigger_characters = getattr(provider, "trigger_characters", None)
        self.set_autocomplete_trigger_characters(
            list(trigger_characters) if trigger_characters else []
        )

    def set_autocomplete_trigger_characters(
        self, trigger_characters: list[str]
    ) -> None:
        """Set extra symbols that trigger autocomplete at token boundaries."""
        next_characters = list(DEFAULT_AUTOCOMPLETE_TRIGGER_CHARACTERS)
        for character in trigger_characters:
            if (
                len(character) != 1
                or character == "/"
                or is_whitespace_char(character)
                or character in next_characters
            ):
                continue
            next_characters.append(character)
        self._autocomplete_trigger_characters = next_characters
        self._autocomplete_trigger_pattern = _build_trigger_pattern(next_characters)
        self._autocomplete_debounce_pattern = _build_debounce_pattern(next_characters)

    def is_showing_autocomplete(self) -> bool:
        return self._autocomplete_state is not None

    def cancel_autocomplete(self) -> None:
        """Drop pending/visible suggestions and invalidate in-flight requests."""
        self._cancel_autocomplete_request()
        self._clear_autocomplete_ui()

    def _select_list_theme(self) -> SelectListTheme:
        return self._theme.select_list or _IDENTITY_SELECT_LIST_THEME

    # ------------------------------------------------------------------
    # Autocomplete requests
    # ------------------------------------------------------------------

    def _cancel_autocomplete_request(self) -> None:
        self._autocomplete_start_token += 1
        if self._autocomplete_debounce_timer is not None:
            self._autocomplete_debounce_timer.cancel()
            self._autocomplete_debounce_timer = None
        if self._autocomplete_signal is not None:
            self._autocomplete_signal.cancel()
            self._autocomplete_signal = None

    def _clear_autocomplete_ui(self) -> None:
        self._autocomplete_state = None
        self._autocomplete_list = None
        self._autocomplete_prefix = ""

    def _try_trigger_autocomplete(self, explicit_tab: bool = False) -> None:
        self._request_autocomplete(force=False, explicit_tab=explicit_tab)

    def _handle_tab_completion(self) -> None:
        if self._autocomplete_provider is None:
            return

        current_line = self._state.lines[self._state.cursor_line]
        before_cursor = current_line[: self._state.cursor_col]

        if (
            self._is_in_slash_command_context(before_cursor)
            and " " not in before_cursor.lstrip()
        ):
            self._handle_slash_command_completion()
        else:
            self._force_file_autocomplete(True)

    def _handle_slash_command_completion(self) -> None:
        self._request_autocomplete(force=False, explicit_tab=True)

    def _force_file_autocomplete(self, explicit_tab: bool = False) -> None:
        self._request_autocomplete(force=True, explicit_tab=explicit_tab)

    def _request_autocomplete(self, force: bool, explicit_tab: bool) -> None:
        provider = self._autocomplete_provider
        if provider is None:
            return

        if force:
            should_trigger = getattr(provider, "should_trigger_file_completion", None)
            if callable(should_trigger) and not should_trigger(
                list(self._state.lines),
                self._state.cursor_line,
                self._state.cursor_col,
            ):
                return

        self._cancel_autocomplete_request()
        token = self._autocomplete_start_token

        delay = self._autocomplete_debounce_delay(force, explicit_tab)
        if delay > 0:
            timer = threading.Timer(
                delay,
                self._autocomplete_debounce_fired,
                args=(token, force, explicit_tab),
            )
            timer.daemon = True
            self._autocomplete_debounce_timer = timer
            timer.start()
            return

        self._run_autocomplete_request(token, force, explicit_tab, background=False)

    def _autocomplete_debounce_delay(self, force: bool, explicit_tab: bool) -> float:
        if explicit_tab or force:
            return 0.0

        current_line = self._state.lines[self._state.cursor_line]
        text_before_cursor = current_line[: self._state.cursor_col]
        if self._autocomplete_debounce_pattern.search(text_before_cursor):
            return ATTACHMENT_AUTOCOMPLETE_DEBOUNCE_MS / 1000
        return 0.0

    def _autocomplete_debounce_fired(
        self, token: int, force: bool, explicit_tab: bool
    ) -> None:
        self._autocomplete_debounce_timer = None
        self._run_autocomplete_request(token, force, explicit_tab, background=True)

    def _run_autocomplete_request(
        self, token: int, force: bool, explicit_tab: bool, background: bool
    ) -> None:
        provider = self._autocomplete_provider
        if token != self._autocomplete_start_token or provider is None:
            return

        signal = CancellationToken()
        self._autocomplete_signal = signal
        self._autocomplete_request_id += 1
        request_id = self._autocomplete_request_id
        snapshot = (self.get_text(), self._state.cursor_line, self._state.cursor_col)

        try:
            value = provider.get_suggestions(
                list(self._state.lines),
                snapshot[1],
                snapshot[2],
                AutocompleteOptions(signal=signal, force=force),
            )
        except Exception:  # noqa: BLE001 - providers may raise anything
            self._cancel_autocomplete_request()
            return

        if inspect.isawaitable(value):
            future = asyncio.run_coroutine_threadsafe(
                _await_suggestions(
                    cast("Awaitable[AutocompleteSuggestions | None]", value)
                ),
                _ensure_autocomplete_loop(),
            )

            def deliver(finished: object) -> None:
                self._deliver_autocomplete_async(
                    finished, request_id, signal, snapshot, force, explicit_tab
                )

            future.add_done_callback(deliver)
            return

        suggestions = cast("AutocompleteSuggestions | None", value)
        if background:
            self._enqueue_autocomplete_apply(
                lambda: self._apply_autocomplete_result(
                    request_id, signal, snapshot, suggestions, force, explicit_tab
                )
            )
            return
        self._apply_autocomplete_result(
            request_id, signal, snapshot, suggestions, force, explicit_tab
        )

    def _deliver_autocomplete_async(
        self,
        finished: object,
        request_id: int,
        signal: CancellationToken,
        snapshot: tuple[str, int, int],
        force: bool,
        explicit_tab: bool,
    ) -> None:
        suggestions: AutocompleteSuggestions | None = None
        try:
            suggestions = finished.result()  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - provider failures cancel the request
            suggestions = None
            failed = True
        else:
            failed = False

        def apply() -> None:
            if failed:
                self._cancel_autocomplete_request()
                return
            self._apply_autocomplete_result(
                request_id, signal, snapshot, suggestions, force, explicit_tab
            )

        self._enqueue_autocomplete_apply(apply)

    def _enqueue_autocomplete_apply(self, apply: Callable[[], None]) -> None:
        with self._autocomplete_pending_lock:
            self._autocomplete_pending.append(apply)
        self._tui.request_render()

    def _drain_autocomplete(self) -> None:
        """Apply provider results that arrived on a background thread."""
        with self._autocomplete_pending_lock:
            if not self._autocomplete_pending:
                return
            pending = self._autocomplete_pending
            self._autocomplete_pending = []
        for apply in pending:
            apply()

    def _is_autocomplete_request_current(
        self,
        request_id: int,
        signal: CancellationToken,
        snapshot: tuple[str, int, int],
    ) -> bool:
        return (
            not signal.aborted
            and request_id == self._autocomplete_request_id
            and self.get_text() == snapshot[0]
            and self._state.cursor_line == snapshot[1]
            and self._state.cursor_col == snapshot[2]
        )

    def _apply_autocomplete_result(
        self,
        request_id: int,
        signal: CancellationToken,
        snapshot: tuple[str, int, int],
        suggestions: AutocompleteSuggestions | None,
        force: bool,
        explicit_tab: bool,
    ) -> None:
        if not self._is_autocomplete_request_current(request_id, signal, snapshot):
            return

        self._autocomplete_signal = None

        if suggestions is None or not suggestions.items:
            self.cancel_autocomplete()
            self._tui.request_render()
            return

        if force and explicit_tab and len(suggestions.items) == 1:
            item = suggestions.items[0]
            self._push_undo_snapshot()
            self._last_action = None
            self._apply_completion(item, suggestions.prefix)
            if self.on_change is not None:
                self.on_change(self.get_text())
            self._tui.request_render()
            return

        self._apply_autocomplete_suggestions(
            suggestions, "force" if force else "regular"
        )
        self._tui.request_render()

    def _apply_autocomplete_suggestions(
        self, suggestions: AutocompleteSuggestions, state: str
    ) -> None:
        self._autocomplete_prefix = suggestions.prefix
        self._autocomplete_list = self._create_autocomplete_list(
            suggestions.prefix, suggestions.items
        )

        best_match_index = _get_best_autocomplete_match_index(
            suggestions.items, suggestions.prefix
        )
        if best_match_index >= 0:
            self._autocomplete_list.set_selected_index(best_match_index)

        self._autocomplete_state = state

    def _create_autocomplete_list(
        self, prefix: str, items: list[AutocompleteItem]
    ) -> SelectList:
        layout = SLASH_COMMAND_SELECT_LIST_LAYOUT if prefix.startswith("/") else None
        return SelectList(
            [
                SelectItem(
                    value=item.value,
                    label=item.label,
                    description=item.description,
                )
                for item in items
            ],
            self._autocomplete_max_visible,
            self._select_list_theme(),
            layout,
        )

    def _update_autocomplete(self) -> None:
        if self._autocomplete_state is None or self._autocomplete_provider is None:
            return
        self._request_autocomplete(
            force=self._autocomplete_state == "force", explicit_tab=False
        )

    def _apply_completion(self, item: AutocompleteItem, prefix: str) -> None:
        provider = self._autocomplete_provider
        if provider is None:
            return
        result = provider.apply_completion(
            list(self._state.lines),
            self._state.cursor_line,
            self._state.cursor_col,
            item,
            prefix,
        )
        self._state.lines = list(result.lines)
        self._state.cursor_line = result.cursor_line
        self._set_cursor_col(result.cursor_col)

    def _selected_autocomplete_item(self) -> AutocompleteItem | None:
        if self._autocomplete_list is None:
            return None
        selected = self._autocomplete_list.get_selected_item()
        if selected is None:
            return None
        return AutocompleteItem(
            value=selected.value,
            label=selected.label,
            description=selected.description,
        )

    def _is_slash_menu_allowed(self) -> bool:
        return self._state.cursor_line == 0

    def _is_at_start_of_message(self) -> bool:
        if not self._is_slash_menu_allowed():
            return False
        current_line = self._state.lines[self._state.cursor_line]
        before_cursor = current_line[: self._state.cursor_col]
        return before_cursor.strip() in ("", "/")

    def _is_in_slash_command_context(self, text_before_cursor: str) -> bool:
        return self._is_slash_menu_allowed() and text_before_cursor.lstrip().startswith(
            "/"
        )

    def add_to_history(self, text: str) -> None:
        """Add a prompt to history for up/down arrow navigation."""
        trimmed = text.strip()
        if not trimmed:
            return
        if self._history and self._history[0] == trimmed:
            return
        self._history.insert(0, trimmed)
        if len(self._history) > 100:
            self._history.pop()

    def get_text(self) -> str:
        return "\n".join(self._state.lines)

    def get_expanded_text(self) -> str:
        """Return the text with paste markers expanded to their content."""
        return self._expand_paste_markers("\n".join(self._state.lines))

    def get_lines(self) -> list[str]:
        return list(self._state.lines)

    def get_cursor(self) -> dict[str, int]:
        return {"line": self._state.cursor_line, "col": self._state.cursor_col}

    def set_text(self, text: str) -> None:
        self.cancel_autocomplete()
        self._last_action = None
        self._exit_history_browsing()
        normalized = self._normalize_text(text)
        if self.get_text() != normalized:
            self._push_undo_snapshot()
        self._set_text_internal(normalized)

    def insert_text_at_cursor(self, text: str) -> None:
        """Insert text at the cursor as one atomic undo unit."""
        if not text:
            return
        self.cancel_autocomplete()
        self._push_undo_snapshot()
        self._last_action = None
        self._exit_history_browsing()
        self._insert_text_at_cursor_internal(text)

    def invalidate(self) -> None:
        """No cached state to invalidate currently."""

    # ------------------------------------------------------------------
    # Segmentation helpers
    # ------------------------------------------------------------------

    def _valid_paste_ids(self) -> set[int]:
        return set(self._pastes)

    def _segment(self, text: str) -> list[TextSegment]:
        return segment_with_markers(
            text, _indexed_graphemes(text), self._valid_paste_ids()
        )

    def _word_segment_callable(self, text: str) -> list[tuple[str, bool]]:
        merged = segment_with_markers(
            text, _indexed_graphemes(text), self._valid_paste_ids()
        )
        return _word_segments(merged)

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    def render(self, width: int) -> list[str]:
        self._drain_autocomplete()

        max_padding = max(0, (width - 1) // 2)
        padding_x = min(self._padding_x, max_padding)
        content_width = max(1, width - padding_x * 2)

        # With padding the cursor may overflow into it; without padding one
        # column is reserved for the cursor.
        layout_width = max(1, content_width - (0 if padding_x else 1))

        self._last_width = layout_width

        horizontal = self.border_color("─")

        layout_lines = self._layout_text(layout_width)

        terminal_rows = self._tui.terminal.rows
        max_visible_lines = max(5, int(terminal_rows * 0.3))

        cursor_line_index = 0
        for index, layout_line in enumerate(layout_lines):
            if layout_line.has_cursor:
                cursor_line_index = index
                break

        if cursor_line_index < self._scroll_offset:
            self._scroll_offset = cursor_line_index
        elif cursor_line_index >= self._scroll_offset + max_visible_lines:
            self._scroll_offset = cursor_line_index - max_visible_lines + 1

        max_scroll_offset = max(0, len(layout_lines) - max_visible_lines)
        self._scroll_offset = max(0, min(self._scroll_offset, max_scroll_offset))

        visible_lines = layout_lines[
            self._scroll_offset : self._scroll_offset + max_visible_lines
        ]

        result: list[str] = []
        left_padding = " " * padding_x
        right_padding = left_padding

        if self._scroll_offset > 0:
            indicator = f"─── ↑ {self._scroll_offset} more "
            remaining = width - visible_width(indicator)
            if remaining >= 0:
                result.append(self.border_color(indicator + "─" * remaining))
            else:
                result.append(self.border_color(truncate_to_width(indicator, width)))
        else:
            result.append(horizontal * width)

        emit_cursor_marker = self.focused

        for layout_line in visible_lines:
            display_text = layout_line.text
            line_visible_width = visible_width(layout_line.text)
            cursor_in_padding = False

            if layout_line.has_cursor and layout_line.cursor_pos is not None:
                before = display_text[: layout_line.cursor_pos]
                after = display_text[layout_line.cursor_pos :]

                marker = CURSOR_MARKER if emit_cursor_marker else ""

                if after:
                    after_graphemes = self._segment(after)
                    first_grapheme = (
                        after_graphemes[0].segment if after_graphemes else ""
                    )
                    rest_after = after[len(first_grapheme) :]
                    cursor = f"\x1b[7m{first_grapheme}\x1b[0m"
                    display_text = before + marker + cursor + rest_after
                else:
                    cursor = "\x1b[7m \x1b[0m"
                    display_text = before + marker + cursor
                    line_visible_width += 1
                    if line_visible_width > content_width and padding_x > 0:
                        cursor_in_padding = True

            padding = " " * max(0, content_width - line_visible_width)
            line_right_padding = (
                right_padding[1:] if cursor_in_padding else right_padding
            )

            result.append(f"{left_padding}{display_text}{padding}{line_right_padding}")

        lines_below = len(layout_lines) - (self._scroll_offset + len(visible_lines))
        if lines_below > 0:
            indicator = f"─── ↓ {lines_below} more "
            remaining = width - visible_width(indicator)
            result.append(self.border_color(indicator + "─" * max(0, remaining)))
        else:
            result.append(horizontal * width)

        if self._autocomplete_state is not None and self._autocomplete_list is not None:
            for line in self._autocomplete_list.render(content_width):
                line_width = visible_width(line)
                line_padding = " " * max(0, content_width - line_width)
                result.append(f"{left_padding}{line}{line_padding}{right_padding}")

        return result

    def _layout_text(self, content_width: int) -> list[LayoutLine]:
        layout_lines: list[LayoutLine] = []

        if len(self._state.lines) == 0 or self._state.lines == [""]:
            layout_lines.append(LayoutLine("", True, 0))
            return layout_lines

        for i, line in enumerate(self._state.lines):
            is_current_line = i == self._state.cursor_line
            line_visible_width = visible_width(line)

            if line_visible_width <= content_width:
                if is_current_line:
                    layout_lines.append(LayoutLine(line, True, self._state.cursor_col))
                else:
                    layout_lines.append(LayoutLine(line, False))
                continue

            chunks = word_wrap_line(line, content_width, self._segment(line))
            for chunk_index, chunk in enumerate(chunks):
                cursor_pos = self._state.cursor_col
                is_last_chunk = chunk_index == len(chunks) - 1

                has_cursor_in_chunk = False
                adjusted_cursor_pos = 0

                if is_current_line:
                    if is_last_chunk:
                        has_cursor_in_chunk = cursor_pos >= chunk.start_index
                        adjusted_cursor_pos = cursor_pos - chunk.start_index
                    else:
                        has_cursor_in_chunk = (
                            chunk.start_index <= cursor_pos < chunk.end_index
                        )
                        if has_cursor_in_chunk:
                            adjusted_cursor_pos = cursor_pos - chunk.start_index
                            adjusted_cursor_pos = min(
                                adjusted_cursor_pos, len(chunk.text)
                            )

                if has_cursor_in_chunk:
                    layout_lines.append(
                        LayoutLine(chunk.text, True, adjusted_cursor_pos)
                    )
                else:
                    layout_lines.append(LayoutLine(chunk.text, False))

        return layout_lines

    # ------------------------------------------------------------------
    # Input handling
    # ------------------------------------------------------------------

    def handle_input(self, data: str) -> None:
        self._drain_autocomplete()
        kb = get_keybindings()

        if self._jump_mode is not None:
            if kb.matches(data, "tui.editor.jumpForward") or kb.matches(
                data, "tui.editor.jumpBackward"
            ):
                self._jump_mode = None
                return

            printable = decode_printable_key(data)
            if printable is None and data and ord(data[0]) >= 32:
                printable = data
            if printable is not None:
                direction = self._jump_mode
                self._jump_mode = None
                self._jump_to_char(printable, direction)
                return

            # Control character - cancel and fall through to normal handling.
            self._jump_mode = None

        if PASTE_START in data:
            self._is_in_paste = True
            self._paste_buffer = ""
            data = data.replace(PASTE_START, "")

        if self._is_in_paste:
            self._paste_buffer += data
            end_index = self._paste_buffer.find(PASTE_END)
            if end_index != -1:
                paste_content = self._paste_buffer[:end_index]
                if paste_content:
                    self._handle_paste(paste_content)
                self._is_in_paste = False
                remaining = self._paste_buffer[end_index + len(PASTE_END) :]
                self._paste_buffer = ""
                if remaining:
                    self.handle_input(remaining)
                return
            return

        # Ctrl+C - let parent handle (exit/clear).
        if kb.matches(data, "tui.input.copy"):
            return

        if kb.matches(data, "tui.editor.undo"):
            self._undo()
            return

        if self._autocomplete_state is not None and self._autocomplete_list is not None:
            if kb.matches(data, "tui.select.cancel"):
                self.cancel_autocomplete()
                return

            if kb.matches(data, "tui.select.up") or kb.matches(data, "tui.select.down"):
                self._autocomplete_list.handle_input(data)
                return

            if kb.matches(data, "tui.input.tab"):
                item = self._selected_autocomplete_item()
                if item is not None and self._autocomplete_provider is not None:
                    self._push_undo_snapshot()
                    self._last_action = None
                    self._apply_completion(item, self._autocomplete_prefix)
                    self.cancel_autocomplete()
                    if self.on_change is not None:
                        self.on_change(self.get_text())
                return

            if kb.matches(data, "tui.select.confirm"):
                item = self._selected_autocomplete_item()
                if item is not None and self._autocomplete_provider is not None:
                    self._push_undo_snapshot()
                    self._last_action = None
                    self._apply_completion(item, self._autocomplete_prefix)
                    if self._autocomplete_prefix.startswith("/"):
                        self.cancel_autocomplete()
                        # Fall through to submit.
                    else:
                        self.cancel_autocomplete()
                        if self.on_change is not None:
                            self.on_change(self.get_text())
                        return

        if kb.matches(data, "tui.input.tab") and self._autocomplete_state is None:
            self._handle_tab_completion()
            return

        if kb.matches(data, "tui.editor.deleteToLineEnd"):
            self._delete_to_end_of_line()
            return
        if kb.matches(data, "tui.editor.deleteToLineStart"):
            self._delete_to_start_of_line()
            return
        if kb.matches(data, "tui.editor.deleteWordBackward"):
            self._delete_word_backwards()
            return
        if kb.matches(data, "tui.editor.deleteWordForward"):
            self._delete_word_forward()
            return
        if kb.matches(data, "tui.editor.deleteCharBackward") or matches_key(
            data, "shift+backspace"
        ):
            self._handle_backspace()
            return
        if kb.matches(data, "tui.editor.deleteCharForward") or matches_key(
            data, "shift+delete"
        ):
            self._handle_forward_delete()
            return

        if kb.matches(data, "tui.editor.yank"):
            self._yank()
            return
        if kb.matches(data, "tui.editor.yankPop"):
            self._yank_pop()
            return

        if kb.matches(data, "tui.editor.cursorLineStart"):
            self._move_to_line_start()
            return
        if kb.matches(data, "tui.editor.cursorLineEnd"):
            self._move_to_line_end()
            return
        if kb.matches(data, "tui.editor.cursorWordLeft"):
            self._move_word_backwards()
            return
        if kb.matches(data, "tui.editor.cursorWordRight"):
            self._move_word_forwards()
            return

        is_new_line = (
            kb.matches(data, "tui.input.newLine")
            or (len(data) > 1 and ord(data[0]) == 10)
            or data == "\x1b\r"
            or data == "\x1b[13;2~"
            or (len(data) > 1 and "\x1b" in data and "\r" in data)
            or data == "\n"
        )
        if is_new_line:
            if self._should_submit_on_backslash_enter(data, kb):
                self._handle_backspace()
                self._submit_value()
                return
            self._add_new_line()
            return

        if kb.matches(data, "tui.input.submit"):
            if self.disable_submit:
                return

            # Workaround for terminals without Shift+Enter support: a trailing
            # backslash becomes a newline instead of submitting.
            current_line = self._state.lines[self._state.cursor_line]
            if (
                self._state.cursor_col > 0
                and current_line[self._state.cursor_col - 1] == "\\"
            ):
                self._handle_backspace()
                self._add_new_line()
                return

            self._submit_value()
            return

        if kb.matches(data, "tui.editor.cursorUp"):
            if self._is_on_first_visual_line() and (
                self._is_editor_empty()
                or self._history_index > -1
                or self._state.cursor_col == 0
            ):
                self._navigate_history(-1)
            elif self._is_on_first_visual_line():
                self._move_to_line_start()
            else:
                self._move_cursor(-1, 0)
            return
        if kb.matches(data, "tui.editor.cursorDown"):
            if self._history_index > -1 and self._is_on_last_visual_line():
                self._navigate_history(1)
            elif self._is_on_last_visual_line():
                self._move_to_line_end()
            else:
                self._move_cursor(1, 0)
            return
        if kb.matches(data, "tui.editor.cursorRight"):
            self._move_cursor(0, 1)
            return
        if kb.matches(data, "tui.editor.cursorLeft"):
            self._move_cursor(0, -1)
            return

        if kb.matches(data, "tui.editor.pageUp"):
            self._page_scroll(-1)
            return
        if kb.matches(data, "tui.editor.pageDown"):
            self._page_scroll(1)
            return

        if kb.matches(data, "tui.editor.jumpForward"):
            self._jump_mode = "forward"
            return
        if kb.matches(data, "tui.editor.jumpBackward"):
            self._jump_mode = "backward"
            return

        if matches_key(data, "shift+space"):
            self._insert_character(" ")
            return

        printable = decode_printable_key(data)
        if printable is not None:
            self._insert_character(printable)
            return

        if data and ord(data[0]) >= 32:
            self._insert_character(data)

    # ------------------------------------------------------------------
    # History
    # ------------------------------------------------------------------

    def _is_editor_empty(self) -> bool:
        return len(self._state.lines) == 1 and self._state.lines[0] == ""

    def _is_on_first_visual_line(self) -> bool:
        visual_lines = self._build_visual_line_map(self._last_width)
        return self._find_current_visual_line(visual_lines) == 0

    def _is_on_last_visual_line(self) -> bool:
        visual_lines = self._build_visual_line_map(self._last_width)
        return self._find_current_visual_line(visual_lines) == len(visual_lines) - 1

    def _navigate_history(self, direction: int) -> None:
        self._last_action = None
        if not self._history:
            return

        new_index = self._history_index - direction
        if new_index < -1 or new_index >= len(self._history):
            return

        if self._history_index == -1 and new_index >= 0:
            self._push_undo_snapshot()
            self._history_draft = copy.deepcopy(self._state)

        self._history_index = new_index

        if self._history_index == -1:
            draft = self._history_draft
            self._history_draft = None
            if draft is not None:
                self._state = draft
                self._preferred_visual_col = None
                self._snapped_from_cursor_col = None
                self._scroll_offset = 0
                if self.on_change is not None:
                    self.on_change(self.get_text())
            else:
                self._set_text_internal("")
        else:
            self._set_text_internal(
                self._history[self._history_index] or "",
                "start" if direction == -1 else "end",
            )

    def _exit_history_browsing(self) -> None:
        self._history_index = -1
        self._history_draft = None

    def _set_text_internal(self, text: str, cursor_placement: str = "end") -> None:
        lines = text.split("\n")
        self._state.lines = lines or [""]
        self._state.cursor_line = (
            0 if cursor_placement == "start" else len(self._state.lines) - 1
        )
        self._set_cursor_col(
            0
            if cursor_placement == "start"
            else len(self._state.lines[self._state.cursor_line])
        )
        self._scroll_offset = 0

        if self.on_change is not None:
            self.on_change(self.get_text())

    # ------------------------------------------------------------------
    # Text mutation
    # ------------------------------------------------------------------

    def _normalize_text(self, text: str) -> str:
        return text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")

    def _insert_text_at_cursor_internal(self, text: str) -> None:
        if not text:
            return

        normalized = self._normalize_text(text)
        inserted_lines = normalized.split("\n")

        current_line = self._state.lines[self._state.cursor_line]
        before_cursor = current_line[: self._state.cursor_col]
        after_cursor = current_line[self._state.cursor_col :]

        if len(inserted_lines) == 1:
            self._state.lines[self._state.cursor_line] = (
                before_cursor + normalized + after_cursor
            )
            self._set_cursor_col(self._state.cursor_col + len(normalized))
        else:
            self._state.lines = [
                *self._state.lines[: self._state.cursor_line],
                before_cursor + inserted_lines[0],
                *inserted_lines[1:-1],
                inserted_lines[-1] + after_cursor,
                *self._state.lines[self._state.cursor_line + 1 :],
            ]
            self._state.cursor_line += len(inserted_lines) - 1
            self._set_cursor_col(len(inserted_lines[-1]))

        if self.on_change is not None:
            self.on_change(self.get_text())

    def _insert_character(self, char: str, skip_undo_coalescing: bool = False) -> None:
        self._exit_history_browsing()

        # fish-style undo coalescing: consecutive word chars coalesce into one
        # unit, and a space captures the state before itself.
        if not skip_undo_coalescing:
            if is_whitespace_char(char) or self._last_action != "type-word":
                self._push_undo_snapshot()
            self._last_action = "type-word"

        line = self._state.lines[self._state.cursor_line]
        before = line[: self._state.cursor_col]
        after = line[self._state.cursor_col :]

        self._state.lines[self._state.cursor_line] = before + char + after
        self._set_cursor_col(self._state.cursor_col + len(char))

        if self.on_change is not None:
            self.on_change(self.get_text())

        self._maybe_trigger_autocomplete_after_insert(char)

    def _maybe_trigger_autocomplete_after_insert(self, char: str) -> None:
        if self._autocomplete_state is not None:
            self._update_autocomplete()
            return

        current_line = self._state.lines[self._state.cursor_line]
        text_before_cursor = current_line[: self._state.cursor_col]

        # Slash commands at the start of the message.
        if char == "/" and self._is_at_start_of_message():
            self._try_trigger_autocomplete()
        elif char in self._autocomplete_trigger_characters:
            char_before_symbol = (
                text_before_cursor[-2] if len(text_before_cursor) > 1 else ""
            )
            if (
                len(text_before_cursor) == 1
                or char_before_symbol == " "
                or char_before_symbol == "\t"
            ):
                self._try_trigger_autocomplete()
        elif _AUTOCOMPLETE_TYPING_REGEX.search(char) and (
            self._is_in_slash_command_context(text_before_cursor)
            or self._autocomplete_trigger_pattern.search(text_before_cursor)
        ):
            self._try_trigger_autocomplete()

    def _handle_paste(self, pasted_text: str) -> None:
        self.cancel_autocomplete()
        self._exit_history_browsing()
        self._last_action = None

        self._push_undo_snapshot()

        # tmux popups re-encode control bytes inside bracketed paste as CSI-u
        # Ctrl+<letter> sequences; decode them back to the literal byte.
        def _decode(match: re.Match[str]) -> str:
            cp = int(match.group(1))
            if _CTRL_LOWER_START <= cp <= _CTRL_LOWER_END:
                return chr(cp - 96)
            if _CTRL_UPPER_START <= cp <= _CTRL_UPPER_END:
                return chr(cp - 64)
            return match.group(0)

        decoded_text = _CSI_U_CTRL_REGEX.sub(_decode, pasted_text)
        clean_text = self._normalize_text(decoded_text)

        filtered_text = "".join(
            char for char in clean_text if char == "\n" or ord(char) >= 32
        )

        # Prepending a space before a pasted path keeps it readable.
        if filtered_text[:1] in ("/", "~", "."):
            current_line = self._state.lines[self._state.cursor_line]
            char_before_cursor = (
                current_line[self._state.cursor_col - 1]
                if self._state.cursor_col > 0
                else ""
            )
            if char_before_cursor and _WORD_CHAR_REGEX.match(char_before_cursor):
                filtered_text = " " + filtered_text

        pasted_lines = filtered_text.split("\n")
        total_chars = len(filtered_text)

        if len(pasted_lines) > 10 or total_chars > 1000:
            self._paste_counter += 1
            paste_id = self._paste_counter
            self._pastes[paste_id] = filtered_text

            marker = (
                f"[paste #{paste_id} +{len(pasted_lines)} lines]"
                if len(pasted_lines) > 10
                else f"[paste #{paste_id} {total_chars} chars]"
            )
            self._insert_text_at_cursor_internal(marker)
            return

        self._insert_text_at_cursor_internal(filtered_text)

    def _add_new_line(self) -> None:
        self._exit_history_browsing()
        self._last_action = None

        self._push_undo_snapshot()

        current_line = self._state.lines[self._state.cursor_line]
        before = current_line[: self._state.cursor_col]
        after = current_line[self._state.cursor_col :]

        self._state.lines[self._state.cursor_line] = before
        self._state.lines.insert(self._state.cursor_line + 1, after)

        self._state.cursor_line += 1
        self._set_cursor_col(0)

        if self.on_change is not None:
            self.on_change(self.get_text())

    def _should_submit_on_backslash_enter(
        self, data: str, kb: KeybindingsManager
    ) -> bool:
        if self.disable_submit:
            return False
        if not matches_key(data, "enter"):
            return False
        submit_keys = kb.get_keys("tui.input.submit")
        has_shift_enter = "shift+enter" in submit_keys or "shift+return" in submit_keys
        if not has_shift_enter:
            return False

        current_line = self._state.lines[self._state.cursor_line]
        return (
            self._state.cursor_col > 0
            and current_line[self._state.cursor_col - 1] == "\\"
        )

    def _submit_value(self) -> None:
        self.cancel_autocomplete()
        result = self._expand_paste_markers("\n".join(self._state.lines)).strip()

        self._state = EditorState(lines=[""], cursor_line=0, cursor_col=0)
        self._pastes.clear()
        self._paste_counter = 0
        self._exit_history_browsing()
        self._scroll_offset = 0
        self._undo_stack.clear()
        self._last_action = None

        if self.on_change is not None:
            self.on_change("")
        if self.on_submit is not None:
            self.on_submit(result)

    def _handle_backspace(self) -> None:
        self._exit_history_browsing()
        self._last_action = None

        if self._state.cursor_col > 0:
            self._push_undo_snapshot()

            line = self._state.lines[self._state.cursor_line]
            before_cursor = line[: self._state.cursor_col]

            segments = self._segment(before_cursor)
            grapheme_length = len(segments[-1].segment) if segments else 1

            before = line[: self._state.cursor_col - grapheme_length]
            after = line[self._state.cursor_col :]

            self._state.lines[self._state.cursor_line] = before + after
            self._set_cursor_col(self._state.cursor_col - grapheme_length)
        elif self._state.cursor_line > 0:
            self._push_undo_snapshot()

            current_line = self._state.lines[self._state.cursor_line]
            previous_line = self._state.lines[self._state.cursor_line - 1]

            self._state.lines[self._state.cursor_line - 1] = (
                previous_line + current_line
            )
            self._state.lines.pop(self._state.cursor_line)

            self._state.cursor_line -= 1
            self._set_cursor_col(len(previous_line))

        if self.on_change is not None:
            self.on_change(self.get_text())

        self._maybe_retrigger_autocomplete_after_delete()

    def _maybe_retrigger_autocomplete_after_delete(self) -> None:
        if self._autocomplete_state is not None:
            self._update_autocomplete()
            return

        current_line = self._state.lines[self._state.cursor_line]
        text_before_cursor = current_line[: self._state.cursor_col]
        if self._is_in_slash_command_context(
            text_before_cursor
        ) or self._autocomplete_trigger_pattern.search(text_before_cursor):
            self._try_trigger_autocomplete()

    def _set_cursor_col(self, col: int) -> None:
        self._state.cursor_col = col
        self._preferred_visual_col = None
        self._snapped_from_cursor_col = None

    def _move_to_line_start(self) -> None:
        self._last_action = None
        self._set_cursor_col(0)

    def _move_to_line_end(self) -> None:
        self._last_action = None
        self._set_cursor_col(len(self._state.lines[self._state.cursor_line]))

    def _delete_to_start_of_line(self) -> None:
        self._exit_history_browsing()

        current_line = self._state.lines[self._state.cursor_line]

        if self._state.cursor_col > 0:
            self._push_undo_snapshot()

            deleted_text = current_line[: self._state.cursor_col]
            self._kill_ring.push(
                deleted_text,
                PushOptions(prepend=True, accumulate=self._last_action == "kill"),
            )
            self._last_action = "kill"

            self._state.lines[self._state.cursor_line] = current_line[
                self._state.cursor_col :
            ]
            self._set_cursor_col(0)
        elif self._state.cursor_line > 0:
            self._push_undo_snapshot()

            self._kill_ring.push(
                "\n",
                PushOptions(prepend=True, accumulate=self._last_action == "kill"),
            )
            self._last_action = "kill"

            previous_line = self._state.lines[self._state.cursor_line - 1]
            self._state.lines[self._state.cursor_line - 1] = (
                previous_line + current_line
            )
            self._state.lines.pop(self._state.cursor_line)
            self._state.cursor_line -= 1
            self._set_cursor_col(len(previous_line))

        if self.on_change is not None:
            self.on_change(self.get_text())

    def _delete_to_end_of_line(self) -> None:
        self._exit_history_browsing()

        current_line = self._state.lines[self._state.cursor_line]

        if self._state.cursor_col < len(current_line):
            self._push_undo_snapshot()

            deleted_text = current_line[self._state.cursor_col :]
            self._kill_ring.push(
                deleted_text,
                PushOptions(prepend=False, accumulate=self._last_action == "kill"),
            )
            self._last_action = "kill"

            self._state.lines[self._state.cursor_line] = current_line[
                : self._state.cursor_col
            ]
        elif self._state.cursor_line < len(self._state.lines) - 1:
            self._push_undo_snapshot()

            self._kill_ring.push(
                "\n",
                PushOptions(prepend=False, accumulate=self._last_action == "kill"),
            )
            self._last_action = "kill"

            next_line = self._state.lines[self._state.cursor_line + 1]
            self._state.lines[self._state.cursor_line] = current_line + next_line
            self._state.lines.pop(self._state.cursor_line + 1)

        if self.on_change is not None:
            self.on_change(self.get_text())

    def _delete_word_backwards(self) -> None:
        self._exit_history_browsing()

        current_line = self._state.lines[self._state.cursor_line]

        if self._state.cursor_col == 0:
            if self._state.cursor_line > 0:
                self._push_undo_snapshot()

                self._kill_ring.push(
                    "\n",
                    PushOptions(prepend=True, accumulate=self._last_action == "kill"),
                )
                self._last_action = "kill"

                previous_line = self._state.lines[self._state.cursor_line - 1]
                self._state.lines[self._state.cursor_line - 1] = (
                    previous_line + current_line
                )
                self._state.lines.pop(self._state.cursor_line)
                self._state.cursor_line -= 1
                self._set_cursor_col(len(previous_line))
        else:
            self._push_undo_snapshot()

            was_kill = self._last_action == "kill"

            old_cursor_col = self._state.cursor_col
            self._move_word_backwards()
            delete_from = self._state.cursor_col
            self._set_cursor_col(old_cursor_col)

            deleted_text = current_line[delete_from : self._state.cursor_col]
            self._kill_ring.push(
                deleted_text,
                PushOptions(prepend=True, accumulate=was_kill),
            )
            self._last_action = "kill"

            self._state.lines[self._state.cursor_line] = (
                current_line[:delete_from] + current_line[self._state.cursor_col :]
            )
            self._set_cursor_col(delete_from)

        if self.on_change is not None:
            self.on_change(self.get_text())

    def _delete_word_forward(self) -> None:
        self._exit_history_browsing()

        current_line = self._state.lines[self._state.cursor_line]

        if self._state.cursor_col >= len(current_line):
            if self._state.cursor_line < len(self._state.lines) - 1:
                self._push_undo_snapshot()

                self._kill_ring.push(
                    "\n",
                    PushOptions(prepend=False, accumulate=self._last_action == "kill"),
                )
                self._last_action = "kill"

                next_line = self._state.lines[self._state.cursor_line + 1]
                self._state.lines[self._state.cursor_line] = current_line + next_line
                self._state.lines.pop(self._state.cursor_line + 1)
        else:
            self._push_undo_snapshot()

            was_kill = self._last_action == "kill"

            old_cursor_col = self._state.cursor_col
            self._move_word_forwards()
            delete_to = self._state.cursor_col
            self._set_cursor_col(old_cursor_col)

            deleted_text = current_line[self._state.cursor_col : delete_to]
            self._kill_ring.push(
                deleted_text,
                PushOptions(prepend=False, accumulate=was_kill),
            )
            self._last_action = "kill"

            self._state.lines[self._state.cursor_line] = (
                current_line[: self._state.cursor_col] + current_line[delete_to:]
            )

        if self.on_change is not None:
            self.on_change(self.get_text())

    def _handle_forward_delete(self) -> None:
        self._exit_history_browsing()
        self._last_action = None

        current_line = self._state.lines[self._state.cursor_line]

        if self._state.cursor_col < len(current_line):
            self._push_undo_snapshot()

            after_cursor = current_line[self._state.cursor_col :]
            segments = self._segment(after_cursor)
            grapheme_length = len(segments[0].segment) if segments else 1

            before = current_line[: self._state.cursor_col]
            after = current_line[self._state.cursor_col + grapheme_length :]
            self._state.lines[self._state.cursor_line] = before + after
        elif self._state.cursor_line < len(self._state.lines) - 1:
            self._push_undo_snapshot()

            next_line = self._state.lines[self._state.cursor_line + 1]
            self._state.lines[self._state.cursor_line] = current_line + next_line
            self._state.lines.pop(self._state.cursor_line + 1)

        if self.on_change is not None:
            self.on_change(self.get_text())

        self._maybe_retrigger_autocomplete_after_delete()

    # ------------------------------------------------------------------
    # Visual line mapping and cursor movement
    # ------------------------------------------------------------------

    def _build_visual_line_map(self, width: int) -> list[VisualLine]:
        visual_lines: list[VisualLine] = []

        for i, line in enumerate(self._state.lines):
            line_vis_width = visible_width(line)
            if len(line) == 0:
                visual_lines.append(VisualLine(i, 0, 0))
            elif line_vis_width <= width:
                visual_lines.append(VisualLine(i, 0, len(line)))
            else:
                chunks = word_wrap_line(line, width, self._segment(line))
                visual_lines.extend(
                    VisualLine(
                        i, chunk.start_index, chunk.end_index - chunk.start_index
                    )
                    for chunk in chunks
                )

        return visual_lines

    def _find_visual_line_at(
        self,
        visual_lines: list[VisualLine],
        line: int,
        col: int,
    ) -> int:
        for i, vl in enumerate(visual_lines):
            if vl.logical_line != line:
                continue
            offset = col - vl.start_col
            is_last_segment_of_line = (
                i == len(visual_lines) - 1
                or visual_lines[i + 1].logical_line != vl.logical_line
            )
            if offset >= 0 and (
                offset < vl.length or (is_last_segment_of_line and offset == vl.length)
            ):
                return i
        return len(visual_lines) - 1

    def _find_current_visual_line(self, visual_lines: list[VisualLine]) -> int:
        return self._find_visual_line_at(
            visual_lines, self._state.cursor_line, self._state.cursor_col
        )

    def _move_to_visual_line(
        self,
        visual_lines: list[VisualLine],
        current_visual_line: int,
        target_visual_line: int,
    ) -> None:
        if not (0 <= current_visual_line < len(visual_lines)):
            return
        if not (0 <= target_visual_line < len(visual_lines)):
            return

        current_vl = visual_lines[current_visual_line]
        target_vl = visual_lines[target_visual_line]

        if self._snapped_from_cursor_col is not None:
            vl_index = self._find_visual_line_at(
                visual_lines, current_vl.logical_line, self._snapped_from_cursor_col
            )
            current_visual_col = (
                self._snapped_from_cursor_col - visual_lines[vl_index].start_col
            )
        else:
            current_visual_col = self._state.cursor_col - current_vl.start_col

        is_last_source_segment = (
            current_visual_line == len(visual_lines) - 1
            or visual_lines[current_visual_line + 1].logical_line
            != current_vl.logical_line
        )
        source_max_visual_col = (
            current_vl.length
            if is_last_source_segment
            else max(0, current_vl.length - 1)
        )

        is_last_target_segment = (
            target_visual_line == len(visual_lines) - 1
            or visual_lines[target_visual_line + 1].logical_line
            != target_vl.logical_line
        )
        target_max_visual_col = (
            target_vl.length if is_last_target_segment else max(0, target_vl.length - 1)
        )

        move_to_visual_col = self._compute_vertical_move_column(
            current_visual_col, source_max_visual_col, target_max_visual_col
        )

        self._state.cursor_line = target_vl.logical_line
        target_col = target_vl.start_col + move_to_visual_col
        logical_line = self._state.lines[target_vl.logical_line]
        self._state.cursor_col = min(target_col, len(logical_line))

        # Snap to atomic segment boundaries (e.g. paste markers).
        segments = self._segment(logical_line)
        for seg in segments:
            if seg.index > self._state.cursor_col:
                break
            if len(seg.segment) <= 1:
                continue
            if self._state.cursor_col < seg.index + len(seg.segment):
                is_continuation = seg.index < target_vl.start_col
                is_moving_down = target_visual_line > current_visual_line

                if is_continuation and is_moving_down:
                    seg_end = seg.index + len(seg.segment)
                    next = target_visual_line + 1
                    while (
                        next < len(visual_lines)
                        and visual_lines[next].logical_line == target_vl.logical_line
                        and visual_lines[next].start_col < seg_end
                    ):
                        next += 1
                    if next < len(visual_lines):
                        self._move_to_visual_line(
                            visual_lines, current_visual_line, next
                        )
                        return

                self._snapped_from_cursor_col = self._state.cursor_col
                self._state.cursor_col = seg.index
                return

        self._snapped_from_cursor_col = None

    def _compute_vertical_move_column(
        self,
        current_visual_col: int,
        source_max_visual_col: int,
        target_max_visual_col: int,
    ) -> int:
        has_preferred = self._preferred_visual_col is not None
        cursor_in_middle = current_visual_col < source_max_visual_col
        target_too_short = target_max_visual_col < current_visual_col

        if not has_preferred or cursor_in_middle:
            if target_too_short:
                self._preferred_visual_col = current_visual_col
                return target_max_visual_col
            self._preferred_visual_col = None
            return current_visual_col

        preferred = self._preferred_visual_col
        target_cant_fit_preferred = (
            preferred is not None and target_max_visual_col < preferred
        )
        if target_too_short or target_cant_fit_preferred:
            return target_max_visual_col

        if preferred is not None:
            self._preferred_visual_col = None
            return preferred
        return current_visual_col

    def _move_cursor(self, delta_line: int, delta_col: int) -> None:
        self._last_action = None
        visual_lines = self._build_visual_line_map(self._last_width)
        current_visual_line = self._find_current_visual_line(visual_lines)

        if delta_line != 0:
            target_visual_line = current_visual_line + delta_line
            if 0 <= target_visual_line < len(visual_lines):
                self._move_to_visual_line(
                    visual_lines, current_visual_line, target_visual_line
                )

        if delta_col != 0:
            current_line = self._state.lines[self._state.cursor_line]

            if delta_col > 0:
                if self._state.cursor_col < len(current_line):
                    after_cursor = current_line[self._state.cursor_col :]
                    segments = self._segment(after_cursor)
                    self._set_cursor_col(
                        self._state.cursor_col
                        + (len(segments[0].segment) if segments else 1)
                    )
                elif self._state.cursor_line < len(self._state.lines) - 1:
                    self._state.cursor_line += 1
                    self._set_cursor_col(0)
                else:
                    current_vl = visual_lines[current_visual_line]
                    self._preferred_visual_col = (
                        self._state.cursor_col - current_vl.start_col
                    )
            elif self._state.cursor_col > 0:
                before_cursor = current_line[: self._state.cursor_col]
                segments = self._segment(before_cursor)
                self._set_cursor_col(
                    self._state.cursor_col
                    - (len(segments[-1].segment) if segments else 1)
                )
            elif self._state.cursor_line > 0:
                self._state.cursor_line -= 1
                prev_line = self._state.lines[self._state.cursor_line]
                self._set_cursor_col(len(prev_line))

        # Keep an open picker in sync with the new cursor position.
        if self._autocomplete_state is not None:
            self._update_autocomplete()

    def _page_scroll(self, direction: int) -> None:
        self._last_action = None
        terminal_rows = self._tui.terminal.rows
        page_size = max(5, int(terminal_rows * 0.3))

        visual_lines = self._build_visual_line_map(self._last_width)
        current_visual_line = self._find_current_visual_line(visual_lines)
        target_visual_line = max(
            0,
            min(len(visual_lines) - 1, current_visual_line + direction * page_size),
        )

        self._move_to_visual_line(visual_lines, current_visual_line, target_visual_line)

    def _move_word_backwards(self) -> None:
        self._last_action = None
        current_line = self._state.lines[self._state.cursor_line]

        if self._state.cursor_col == 0:
            if self._state.cursor_line > 0:
                self._state.cursor_line -= 1
                prev_line = self._state.lines[self._state.cursor_line]
                self._set_cursor_col(len(prev_line))
            return

        self._set_cursor_col(
            find_word_backward(
                current_line,
                self._state.cursor_col,
                segment=self._word_segment_callable,
                is_atomic_segment=is_paste_marker,
            )
        )

    def _move_word_forwards(self) -> None:
        self._last_action = None
        current_line = self._state.lines[self._state.cursor_line]

        if self._state.cursor_col >= len(current_line):
            if self._state.cursor_line < len(self._state.lines) - 1:
                self._state.cursor_line += 1
                self._set_cursor_col(0)
            return

        self._set_cursor_col(
            find_word_forward(
                current_line,
                self._state.cursor_col,
                segment=self._word_segment_callable,
                is_atomic_segment=is_paste_marker,
            )
        )

    # ------------------------------------------------------------------
    # Kill ring and undo
    # ------------------------------------------------------------------

    def _yank(self) -> None:
        if len(self._kill_ring) == 0:
            return

        self._push_undo_snapshot()

        text = self._kill_ring.peek()
        if text is not None:
            self._insert_yanked_text(text)

        self._last_action = "yank"

    def _yank_pop(self) -> None:
        if self._last_action != "yank" or len(self._kill_ring) <= 1:
            return

        self._push_undo_snapshot()

        self._delete_yanked_text()
        self._kill_ring.rotate()

        text = self._kill_ring.peek()
        if text is not None:
            self._insert_yanked_text(text)

        self._last_action = "yank"

    def _insert_yanked_text(self, text: str) -> None:
        self._exit_history_browsing()
        lines = text.split("\n")

        if len(lines) == 1:
            current_line = self._state.lines[self._state.cursor_line]
            before = current_line[: self._state.cursor_col]
            after = current_line[self._state.cursor_col :]
            self._state.lines[self._state.cursor_line] = before + text + after
            self._set_cursor_col(self._state.cursor_col + len(text))
        else:
            current_line = self._state.lines[self._state.cursor_line]
            before = current_line[: self._state.cursor_col]
            after = current_line[self._state.cursor_col :]

            self._state.lines[self._state.cursor_line] = before + lines[0]

            for i in range(1, len(lines) - 1):
                self._state.lines.insert(self._state.cursor_line + i, lines[i])

            last_line_index = self._state.cursor_line + len(lines) - 1
            self._state.lines.insert(last_line_index, lines[-1] + after)

            self._state.cursor_line = last_line_index
            self._set_cursor_col(len(lines[-1]))

        if self.on_change is not None:
            self.on_change(self.get_text())

    def _delete_yanked_text(self) -> None:
        yanked_text = self._kill_ring.peek()
        if not yanked_text:
            return

        yank_lines = yanked_text.split("\n")

        if len(yank_lines) == 1:
            current_line = self._state.lines[self._state.cursor_line]
            delete_len = len(yanked_text)
            before = current_line[: self._state.cursor_col - delete_len]
            after = current_line[self._state.cursor_col :]
            self._state.lines[self._state.cursor_line] = before + after
            self._set_cursor_col(self._state.cursor_col - delete_len)
        else:
            start_line = self._state.cursor_line - (len(yank_lines) - 1)
            start_col = len(self._state.lines[start_line]) - len(yank_lines[0])

            after_cursor = self._state.lines[self._state.cursor_line][
                self._state.cursor_col :
            ]
            before_yank = self._state.lines[start_line][:start_col]

            self._state.lines[start_line : start_line + len(yank_lines)] = [
                before_yank + after_cursor
            ]

            self._state.cursor_line = start_line
            self._set_cursor_col(start_col)

        if self.on_change is not None:
            self.on_change(self.get_text())

    def _push_undo_snapshot(self) -> None:
        self._undo_stack.push(self._state)

    def _undo(self) -> None:
        self._exit_history_browsing()
        snapshot = self._undo_stack.pop()
        if snapshot is None:
            return
        self._state = snapshot
        self._last_action = None
        self._preferred_visual_col = None
        if self.on_change is not None:
            self.on_change(self.get_text())

    # ------------------------------------------------------------------
    # Character jump
    # ------------------------------------------------------------------

    def _jump_to_char(self, char: str, direction: str) -> None:
        """Jump to the first occurrence of ``char`` in ``direction``."""
        self._last_action = None
        is_forward = direction == "forward"
        lines = self._state.lines

        if is_forward:
            line_indices: range | list[int] = range(self._state.cursor_line, len(lines))
        else:
            line_indices = list(range(self._state.cursor_line, -1, -1))

        for line_idx in line_indices:
            line = lines[line_idx]
            is_current_line = line_idx == self._state.cursor_line

            if is_forward:
                search_from = self._state.cursor_col + 1 if is_current_line else 0
                idx = line.find(char, search_from)
            else:
                search_from = (
                    self._state.cursor_col - 1 if is_current_line else len(line)
                )
                idx = line.rfind(char, 0, max(0, search_from) + 1)

            if idx != -1:
                self._state.cursor_line = line_idx
                self._set_cursor_col(idx)
                return

    # ------------------------------------------------------------------
    # Paste marker expansion
    # ------------------------------------------------------------------

    def _expand_paste_markers(self, text: str) -> str:
        result = text
        for paste_id, paste_content in self._pastes.items():
            marker_regex = re.compile(
                rf"\[paste #{paste_id}( \+\d+ lines|\d+ chars)?\]"
            )
            result = marker_regex.sub(_literal_replacement(paste_content), result)
        return result

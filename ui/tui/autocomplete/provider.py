"""Autocomplete provider for slash commands and file paths."""

import asyncio
import inspect
import posixpath
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from ..text.fuzzy import fuzzy_filter
from .files import FileEntry, walk_directory, walk_directory_with_fd
from .paths import (
    build_completion_value,
    extract_quoted_prefix,
    find_last_delimiter,
    get_file_suggestions,
    parse_path_prefix,
    resolve_scoped_fuzzy_query,
    scoped_path_for_display,
)

_FUZZY_MAX_RESULTS = 100
_FUZZY_TOP_ENTRIES = 20


class CancellationToken:
    """Asyncio-friendly stand-in for ``AbortSignal``.

    Implements the ``files.AbortSignal`` protocol: ``aborted`` plus callback
    registration, so long-running searches can react to cancellation.
    """

    def __init__(self) -> None:
        """Create a token that is not yet cancelled."""
        self._aborted = False
        self._callbacks: list[Callable[[], None]] = []

    @property
    def aborted(self) -> bool:
        return self._aborted

    def cancel(self) -> None:
        if self._aborted:
            return
        self._aborted = True
        callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            callback()

    def add_callback(self, callback: Callable[[], None]) -> None:
        if not self._aborted:
            self._callbacks.append(callback)

    def remove_callback(self, callback: Callable[[], None]) -> None:
        with suppress(ValueError):
            self._callbacks.remove(callback)


async def _maybe_await[T](value: Awaitable[T] | T) -> T:
    if inspect.isawaitable(value):
        return await value
    return value


@dataclass
class AutocompleteItem:
    """A single completion candidate."""

    value: str
    label: str
    description: str | None = None


@dataclass(frozen=True)
class AutocompleteSuggestions:
    """Suggestions plus the prefix they were matched against (e.g. ``/`` or ``src/``)."""

    items: list[AutocompleteItem]
    prefix: str


ArgumentCompletions = Callable[
    [str], Awaitable[list[AutocompleteItem] | None] | list[AutocompleteItem] | None
]


@dataclass
class SlashCommand:
    """A slash command, optionally completing its arguments."""

    name: str
    description: str | None = None
    argument_hint: str | None = None
    get_argument_completions: ArgumentCompletions | None = None


@dataclass
class AutocompleteOptions:
    """Per-request options matching upstream ``{signal, force}``."""

    signal: CancellationToken = field(default_factory=CancellationToken)
    force: bool = False


@dataclass
class CompletionResult:
    """Editor state after applying a completion."""

    lines: list[str]
    cursor_line: int
    cursor_col: int


@runtime_checkable
class AutocompleteProvider(Protocol):
    """Provider contract; ``get_suggestions`` may be sync or async (see the controller)."""

    def get_suggestions(
        self,
        lines: list[str],
        cursor_line: int,
        cursor_col: int,
        options: AutocompleteOptions | None = None,
    ) -> Awaitable[AutocompleteSuggestions | None] | AutocompleteSuggestions | None: ...

    def apply_completion(
        self,
        lines: list[str],
        cursor_line: int,
        cursor_col: int,
        item: AutocompleteItem,
        prefix: str,
    ) -> CompletionResult: ...

    def should_trigger_file_completion(
        self, lines: list[str], cursor_line: int, cursor_col: int
    ) -> bool: ...


@dataclass(frozen=True)
class _CommandItem:
    name: str
    label: str
    description: str | None


class CombinedAutocompleteProvider:
    """Handles slash commands, command arguments and file paths.

    ``@`` search uses ``fd_path`` when given. Without one it falls back to the
    gitignore-aware directory walk (upstream returned no ``@`` suggestions when
    ``fd`` was unavailable).
    """

    def __init__(
        self,
        commands: Sequence[SlashCommand | AutocompleteItem] = (),
        base_path: str = ".",
        fd_path: str | None = None,
    ) -> None:
        """Create a provider with commands and a base directory."""
        self.commands = list(commands)
        self.base_path = base_path
        self.fd_path = fd_path

    async def get_suggestions(
        self,
        lines: list[str],
        cursor_line: int,
        cursor_col: int,
        options: AutocompleteOptions | None = None,
    ) -> AutocompleteSuggestions | None:
        options = options or AutocompleteOptions()
        current_line = lines[cursor_line] if 0 <= cursor_line < len(lines) else ""
        text_before_cursor = current_line[:cursor_col]

        at_prefix = self._extract_at_prefix(text_before_cursor)
        if at_prefix is not None:
            parsed = parse_path_prefix(at_prefix)
            suggestions = await self._get_fuzzy_file_suggestions(
                parsed.raw_prefix,
                is_quoted_prefix=parsed.is_quoted_prefix,
                signal=options.signal,
            )
            if not suggestions:
                return None
            return AutocompleteSuggestions(items=suggestions, prefix=at_prefix)

        if not options.force and text_before_cursor.startswith("/"):
            space_index = text_before_cursor.find(" ")

            if space_index == -1:
                prefix = text_before_cursor[1:]
                command_items = [_command_item(command) for command in self.commands]
                filtered = fuzzy_filter(command_items, prefix, lambda item: item.name)
                if not filtered:
                    return None
                return AutocompleteSuggestions(
                    items=[
                        AutocompleteItem(
                            value=item.name,
                            label=item.label,
                            description=item.description,
                        )
                        for item in filtered
                    ],
                    prefix=text_before_cursor,
                )

            command_name = text_before_cursor[1:space_index]
            argument_text = text_before_cursor[space_index + 1 :]

            command = next(
                (
                    candidate
                    for candidate in self.commands
                    if _command_name(candidate) == command_name
                ),
                None,
            )
            if (
                not isinstance(command, SlashCommand)
                or command.get_argument_completions is None
            ):
                return None

            argument_suggestions = await _maybe_await(
                command.get_argument_completions(argument_text)
            )
            if not isinstance(argument_suggestions, list) or not argument_suggestions:
                return None

            return AutocompleteSuggestions(
                items=argument_suggestions, prefix=argument_text
            )

        path_match = self._extract_path_prefix(text_before_cursor, options.force)
        if path_match is None:
            return None

        suggestions = self._get_file_suggestions(path_match)
        if not suggestions:
            return None

        return AutocompleteSuggestions(items=suggestions, prefix=path_match)

    def apply_completion(
        self,
        lines: list[str],
        cursor_line: int,
        cursor_col: int,
        item: AutocompleteItem,
        prefix: str,
    ) -> CompletionResult:
        current_line = lines[cursor_line] if 0 <= cursor_line < len(lines) else ""
        before_prefix = current_line[: cursor_col - len(prefix)]
        after_cursor = current_line[cursor_col:]
        is_quoted_prefix = prefix.startswith(('"', '@"'))
        has_leading_quote_after_cursor = after_cursor.startswith('"')
        has_trailing_quote_in_item = item.value.endswith('"')
        adjusted_after_cursor = (
            after_cursor[1:]
            if is_quoted_prefix
            and has_trailing_quote_in_item
            and has_leading_quote_after_cursor
            else after_cursor
        )

        new_lines = list(lines)

        # Slash command name: start of the line, no path separator after the first /.
        is_slash_command = (
            prefix.startswith("/")
            and before_prefix.strip() == ""
            and "/" not in prefix[1:]
        )
        if is_slash_command:
            new_lines[cursor_line] = (
                f"{before_prefix}/{item.value} {adjusted_after_cursor}"
            )
            return CompletionResult(
                lines=new_lines,
                cursor_line=cursor_line,
                cursor_col=len(before_prefix)
                + len(item.value)
                + 2,  # +2 for "/" and the space
            )

        if prefix.startswith("@"):
            # File attachment: no trailing space after directories, so the user
            # can keep completing inside them.
            is_directory = item.label.endswith("/")
            suffix = "" if is_directory else " "
            new_lines[cursor_line] = (
                f"{before_prefix}{item.value}{suffix}{adjusted_after_cursor}"
            )
            has_trailing_quote = item.value.endswith('"')
            cursor_offset = (
                len(item.value) - 1
                if is_directory and has_trailing_quote
                else len(item.value)
            )
            return CompletionResult(
                lines=new_lines,
                cursor_line=cursor_line,
                cursor_col=len(before_prefix) + cursor_offset + len(suffix),
            )

        # Command arguments and plain file paths share the same insertion logic.
        new_lines[cursor_line] = f"{before_prefix}{item.value}{adjusted_after_cursor}"
        is_directory = item.label.endswith("/")
        has_trailing_quote = item.value.endswith('"')
        cursor_offset = (
            len(item.value) - 1
            if is_directory and has_trailing_quote
            else len(item.value)
        )
        return CompletionResult(
            lines=new_lines,
            cursor_line=cursor_line,
            cursor_col=len(before_prefix) + cursor_offset,
        )

    def should_trigger_file_completion(
        self, lines: list[str], cursor_line: int, cursor_col: int
    ) -> bool:
        current_line = lines[cursor_line] if 0 <= cursor_line < len(lines) else ""
        text_before_cursor = current_line[:cursor_col]

        # Don't trigger while typing a slash command at the start of the line.
        trimmed = text_before_cursor.strip()
        return not (trimmed.startswith("/") and " " not in trimmed)

    def _extract_at_prefix(self, text: str) -> str | None:
        quoted_prefix = extract_quoted_prefix(text)
        if quoted_prefix is not None and quoted_prefix.startswith('@"'):
            return quoted_prefix

        last_delimiter_index = find_last_delimiter(text)
        token_start = 0 if last_delimiter_index == -1 else last_delimiter_index + 1

        if token_start < len(text) and text[token_start] == "@":
            return text[token_start:]

        return None

    def _extract_path_prefix(
        self, text: str, force_extract: bool = False
    ) -> str | None:
        quoted_prefix = extract_quoted_prefix(text)
        if quoted_prefix is not None:
            return quoted_prefix

        last_delimiter_index = find_last_delimiter(text)
        path_prefix = (
            text if last_delimiter_index == -1 else text[last_delimiter_index + 1 :]
        )

        if force_extract:
            return path_prefix

        # Natural triggers: looks like a path, ends with /, starts with ~/, . or a
        # separator. Empty only right after a space.
        if "/" in path_prefix or path_prefix.startswith((".", "~/")):
            return path_prefix

        if path_prefix == "" and text.endswith(" "):
            return path_prefix

        return None

    def _get_file_suggestions(self, prefix: str) -> list[AutocompleteItem]:
        return [
            AutocompleteItem(value=value, label=label)
            for value, label in get_file_suggestions(self.base_path, prefix)
        ]

    @staticmethod
    def _score_entry(file_path: str, query: str, is_directory: bool) -> int:
        """Score an entry against the query (higher is better); directories get a bonus."""
        file_name = posixpath.basename(file_path.rstrip("/"))
        lower_file_name = file_name.lower()
        lower_query = query.lower()

        score = 0
        if lower_file_name == lower_query:
            score = 100
        elif lower_file_name.startswith(lower_query):
            score = 80
        elif lower_query in lower_file_name:
            score = 50
        elif lower_query in file_path.lower():
            score = 30

        if is_directory and score > 0:
            score += 10

        return score

    async def _get_fuzzy_file_suggestions(
        self,
        query: str,
        *,
        is_quoted_prefix: bool,
        signal: CancellationToken,
    ) -> list[AutocompleteItem]:
        if signal.aborted:
            return []

        scoped_query = resolve_scoped_fuzzy_query(self.base_path, query)
        base_dir = scoped_query.base_dir if scoped_query is not None else self.base_path
        fd_query = scoped_query.query if scoped_query is not None else query

        try:
            if self.fd_path:
                entries = await walk_directory_with_fd(
                    base_dir, self.fd_path, fd_query, _FUZZY_MAX_RESULTS, signal
                )
            else:
                entries = await asyncio.to_thread(
                    walk_directory, base_dir, fd_query, _FUZZY_MAX_RESULTS, signal
                )
        except OSError:
            return []

        if signal.aborted:
            return []

        scored_entries: list[tuple[int, FileEntry]] = []
        for entry in entries:
            score = (
                self._score_entry(entry.path, fd_query, entry.is_directory)
                if fd_query
                else 1
            )
            if score > 0:
                scored_entries.append((score, entry))

        scored_entries.sort(key=lambda scored: scored[0], reverse=True)

        suggestions: list[AutocompleteItem] = []
        for _score, entry in scored_entries[:_FUZZY_TOP_ENTRIES]:
            path_without_slash = entry.path[:-1] if entry.is_directory else entry.path
            display_path = (
                scoped_path_for_display(scoped_query.display_base, path_without_slash)
                if scoped_query is not None
                else path_without_slash
            )
            entry_name = posixpath.basename(path_without_slash)
            completion_path = f"{display_path}/" if entry.is_directory else display_path
            value = build_completion_value(
                completion_path,
                is_directory=entry.is_directory,
                is_at_prefix=True,
                is_quoted_prefix=is_quoted_prefix,
            )

            suggestions.append(
                AutocompleteItem(
                    value=value,
                    label=entry_name + ("/" if entry.is_directory else ""),
                    description=display_path,
                )
            )

        return suggestions


def _command_name(command: SlashCommand | AutocompleteItem) -> str:
    return command.name if isinstance(command, SlashCommand) else command.value


def _command_item(command: SlashCommand | AutocompleteItem) -> _CommandItem:
    if isinstance(command, SlashCommand):
        name = command.name
        hint = command.argument_hint
        description = command.description or ""
    else:
        name = command.value
        hint = None
        description = command.description or ""

    if hint:
        full_description = f"{hint} — {description}" if description else hint
    else:
        full_description = description

    return _CommandItem(name=name, label=name, description=full_description or None)

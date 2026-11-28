"""Path completion helpers."""

import os
import posixpath
from dataclasses import dataclass

PATH_DELIMITERS = frozenset({" ", "\t", '"', "'", "="})


def to_display_path(value: str) -> str:
    """Normalize Windows separators to forward slashes for display."""
    return value.replace("\\", "/")


def dirname(path: str) -> str:
    """Like Node's ``path.dirname``: the parent directory, ``"."`` when absent."""
    return posixpath.dirname(path) or "."


def basename(path: str) -> str:
    """Like Node's ``path.basename``: the final component, trailing slashes ignored."""
    trimmed = path.rstrip("/")
    return posixpath.basename(trimmed) if trimmed else ""


def join(base: str, rest: str) -> str:
    """Like Node's ``path.join``: join and normalize, without a trailing slash."""
    return posixpath.normpath(posixpath.join(base, rest))


def find_last_delimiter(text: str) -> int:
    """Return the index of the last path delimiter, or -1 when absent."""
    for i in range(len(text) - 1, -1, -1):
        if text[i] in PATH_DELIMITERS:
            return i
    return -1


def find_unclosed_quote_start(text: str) -> int | None:
    """Return the index of the opening quote for an unclosed quote, if any."""
    in_quotes = False
    quote_start = -1

    for i, character in enumerate(text):
        if character == '"':
            in_quotes = not in_quotes
            if in_quotes:
                quote_start = i

    return quote_start if in_quotes else None


def is_token_start(text: str, index: int) -> bool:
    """Return whether ``index`` starts a new token."""
    return index == 0 or text[index - 1] in PATH_DELIMITERS


def extract_quoted_prefix(text: str) -> str | None:
    """Return the path token inside an unclosed quote, if any."""
    quote_start = find_unclosed_quote_start(text)
    if quote_start is None:
        return None

    if quote_start > 0 and text[quote_start - 1] == "@":
        if not is_token_start(text, quote_start - 1):
            return None
        return text[quote_start - 1 :]

    if not is_token_start(text, quote_start):
        return None

    return text[quote_start:]


@dataclass(frozen=True)
class PathPrefix:
    """A parsed path token: raw path plus how it was introduced."""

    raw_prefix: str
    is_at_prefix: bool
    is_quoted_prefix: bool


def parse_path_prefix(prefix: str) -> PathPrefix:
    """Split a raw completion prefix into its path and quoting state."""
    if prefix.startswith('@"'):
        return PathPrefix(
            raw_prefix=prefix[2:], is_at_prefix=True, is_quoted_prefix=True
        )
    if prefix.startswith('"'):
        return PathPrefix(
            raw_prefix=prefix[1:], is_at_prefix=False, is_quoted_prefix=True
        )
    if prefix.startswith("@"):
        return PathPrefix(
            raw_prefix=prefix[1:], is_at_prefix=True, is_quoted_prefix=False
        )
    return PathPrefix(raw_prefix=prefix, is_at_prefix=False, is_quoted_prefix=False)


def build_completion_value(
    path: str, *, is_directory: bool, is_at_prefix: bool, is_quoted_prefix: bool
) -> str:
    """Build the text inserted for a completed path, adding quotes when needed."""
    needs_quotes = is_quoted_prefix or " " in path
    prefix = "@" if is_at_prefix else ""

    if not needs_quotes:
        return f"{prefix}{path}"

    return f'{prefix}"{path}"'


def expand_home_path(path: str) -> str:
    """Expand a leading ``~/`` or ``~`` to the user's home directory."""
    if path.startswith("~/"):
        expanded_path = join(os.path.expanduser("~"), path[2:])
        if path.endswith("/") and not expanded_path.endswith("/"):
            return f"{expanded_path}/"
        return expanded_path
    if path == "~":
        return os.path.expanduser("~")
    return path


@dataclass(frozen=True)
class ScopedQuery:
    """A fuzzy query scoped to a subdirectory (``src/foo`` -> ``src/`` + ``foo``)."""

    base_dir: str
    query: str
    display_base: str


def resolve_scoped_fuzzy_query(base_path: str, raw_query: str) -> ScopedQuery | None:
    """Split a query like ``src/foo`` into a base directory and fuzzy query."""
    normalized_query = to_display_path(raw_query)
    slash_index = normalized_query.rfind("/")
    if slash_index == -1:
        return None

    display_base = normalized_query[: slash_index + 1]
    query = normalized_query[slash_index + 1 :]

    if display_base.startswith("~/"):
        base_dir = expand_home_path(display_base)
    elif display_base.startswith("/"):
        base_dir = display_base
    else:
        base_dir = join(base_path, display_base)

    if not os.path.isdir(base_dir):
        return None

    return ScopedQuery(base_dir=base_dir, query=query, display_base=display_base)


def scoped_path_for_display(display_base: str, relative_path: str) -> str:
    """Join a display prefix and relative path without doubling separators."""
    normalized_relative_path = to_display_path(relative_path)
    if display_base == "/":
        return f"/{normalized_relative_path}"
    return f"{to_display_path(display_base)}{normalized_relative_path}"


def get_file_suggestions(base_path: str, prefix: str) -> list[tuple[str, str]]:
    """List directory entries matching ``prefix``, as ``(value, label)`` pairs.

    The value is what gets inserted into the editor (including any ``@``/quotes);
    the label is the entry name with a trailing ``/`` for directories.
    """
    try:
        parsed = parse_path_prefix(prefix)
        raw_prefix = parsed.raw_prefix
        expanded_prefix = raw_prefix
        if expanded_prefix.startswith("~"):
            expanded_prefix = expand_home_path(expanded_prefix)

        is_root_prefix = raw_prefix in {"", "./", "../", "~", "~/", "/"} or (
            parsed.is_at_prefix and raw_prefix == ""
        )
        if is_root_prefix or raw_prefix.endswith("/"):
            # Complete from the specified position (including inside the directory).
            search_dir = (
                expanded_prefix
                if raw_prefix.startswith("~") or expanded_prefix.startswith("/")
                else join(base_path, expanded_prefix)
            )
            search_prefix = ""
        else:
            # Split into directory and file prefix.
            directory = dirname(expanded_prefix)
            search_prefix = basename(expanded_prefix)
            search_dir = (
                directory
                if raw_prefix.startswith("~") or expanded_prefix.startswith("/")
                else join(base_path, directory)
            )

        suggestions: list[tuple[str, str]] = []
        with os.scandir(search_dir) as entries:
            for entry in entries:
                if not entry.name.lower().startswith(search_prefix.lower()):
                    continue

                try:
                    is_directory = entry.is_dir()
                except OSError:
                    is_directory = False

                name = entry.name
                display_prefix = raw_prefix
                if display_prefix.endswith("/"):
                    # Append the entry to the prefix.
                    relative_path = display_prefix + name
                elif "/" in display_prefix or "\\" in display_prefix:
                    if display_prefix.startswith("~/"):
                        # Preserve ~/ format for home directory paths.
                        home_relative_dir = display_prefix[2:]
                        directory_part = dirname(home_relative_dir)
                        relative_path = f"~/{name if directory_part == '.' else join(directory_part, name)}"
                    elif display_prefix.startswith("/"):
                        directory_part = dirname(display_prefix)
                        relative_path = (
                            f"/{name}"
                            if directory_part == "/"
                            else f"{directory_part}/{name}"
                        )
                    else:
                        relative_path = join(dirname(display_prefix), name)
                        # path.join normalizes away ./ prefix, preserve it.
                        if display_prefix.startswith(
                            "./"
                        ) and not relative_path.startswith("./"):
                            relative_path = f"./{relative_path}"
                else:
                    # For standalone entries, preserve ~/ if the original prefix was ~.
                    relative_path = (
                        f"~/{name}" if display_prefix.startswith("~") else name
                    )

                relative_path = to_display_path(relative_path)
                path_value = f"{relative_path}/" if is_directory else relative_path
                value = build_completion_value(
                    path_value,
                    is_directory=is_directory,
                    is_at_prefix=parsed.is_at_prefix,
                    is_quoted_prefix=parsed.is_quoted_prefix,
                )
                suggestions.append((value, name + ("/" if is_directory else "")))

        # Sort directories first, then alphabetically.
        suggestions.sort(
            key=lambda suggestion: (
                not suggestion[0].endswith("/"),
                suggestion[1].casefold(),
                suggestion[1],
            )
        )
        return suggestions
    except OSError:
        # Directory doesn't exist or isn't accessible.
        return []

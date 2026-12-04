"""``grapheme_width``/``visible_width`` helpers.

``wcwidth`` supplies the Unicode width tables (including emoji, regional
indicators and combining marks). The renderer-specific rules remain here:
tabs are three cells wide and control/zero-width clusters never contribute.
"""

from functools import lru_cache

import wcwidth

from .ansi import strip_ansi
from .graphemes import graphemes


def is_printable_ascii(text: str) -> bool:
    """Return whether every code point is printable ASCII (0x20..0x7e)."""
    return text.isascii() and text.isprintable()


@lru_cache(maxsize=4096)
def grapheme_width(segment: str) -> int:
    """Calculate the terminal column width of one grapheme cluster."""
    if segment == "\t":
        return 3
    width = wcwidth.wcswidth(segment)
    return max(width, 0)


_MAX_CACHED_TEXT_LENGTH = 512


def _visible_width_uncached(text: str) -> int:
    """Calculate width without touching the bounded cache."""
    if not text:
        return 0
    if is_printable_ascii(text):
        return len(text)

    clean = text.replace("\t", "   ")
    if "\x1b" in clean:
        clean = strip_ansi(clean)
    return sum(grapheme_width(segment) for segment in graphemes(clean))


@lru_cache(maxsize=512)
def _visible_width_cached(text: str) -> int:
    """Cache widths only for short strings to bound retained memory."""
    return _visible_width_uncached(text)


def visible_width(text: str) -> int:
    """Calculate the visible width of a string, ignoring ANSI sequences."""
    if len(text) <= _MAX_CACHED_TEXT_LENGTH:
        return _visible_width_cached(text)
    # Caching whole streaming snapshots retains O(n) bytes per entry; a 200KB
    # line would pin 100MB for a full 512-entry cache.
    return _visible_width_uncached(text)

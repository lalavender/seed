"""Grapheme segmentation."""

import regex

_CLUSTER = regex.compile(r"\X")


def graphemes(text: str) -> list[str]:
    """Split text into extended grapheme clusters (UAX #29)."""
    return _CLUSTER.findall(text)


CJK_BREAK_REGEX = regex.compile(
    r"[\p{Script_Extensions=Han}"
    r"\p{Script_Extensions=Hiragana}"
    r"\p{Script_Extensions=Katakana}"
    r"\p{Script_Extensions=Hangul}"
    r"\p{Script_Extensions=Bopomofo}]"
)


def is_cjk_break(segment: str) -> bool:
    """Return whether a grapheme cluster contains a CJK break opportunity."""
    return CJK_BREAK_REGEX.search(segment) is not None

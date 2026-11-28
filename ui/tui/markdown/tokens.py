"""Markdown token vocabulary.

Mistune produces a different AST shape than marked, so this module normalizes
it into the small set of block/inline tokens the renderer switches on. Bare
URLs and e-mails are autolinked here (with ``linkify-it-py``) because Mistune's
own ``url`` plugin only understands ``http(s)://``.
"""

import html
import re
from dataclasses import dataclass, field
from typing import Any

from linkify_it import LinkifyIt  # type: ignore[import-untyped]

_MARKER_REGEX = re.compile(r"^ {0,3}(\d{1,9}[.)]|[-+*])(?:[ \t]+|$)")
_FENCE_REGEX = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_LINKIFY = LinkifyIt()


@dataclass(slots=True)
class Token:
    """One Seed-style block or inline token.

    The dataclass mirrors the union of the marked token shapes the renderer
    consumes instead of declaring one class per token type.
    """

    type: str
    text: str = ""
    tokens: list[Token] = field(default_factory=list)
    raw: str = ""
    # heading
    depth: int = 0
    # fenced code
    lang: str | None = None
    # inline link
    href: str | None = None
    # list
    ordered: bool = False
    start: int = 1
    loose: bool = False
    items: list[Token] = field(default_factory=list)
    # list item
    task: bool = False
    checked: bool = False
    marker: str | None = None
    # table
    header: list[list[Token]] = field(default_factory=list)
    rows: list[list[list[Token]]] = field(default_factory=list)


class _MarkerCursor:
    """Consume source list markers in document order."""

    def __init__(self, markers: list[tuple[str, bool]]) -> None:
        self._markers = markers
        self._index = 0

    def take(self, ordered: bool) -> str | None:
        if self._index >= len(self._markers):
            return None
        marker, is_ordered = self._markers[self._index]
        if is_ordered != ordered:
            return None
        self._index += 1
        return f"{marker} "


def collect_source_markers(source: str) -> list[tuple[str, bool]]:
    """Collect list markers from the markdown source in document order.

    Used only for ``preserve_ordered_list_markers``: Mistune does not keep the
    literal marker of each item, so the original marker text is recovered from
    the source lines. Fenced code blocks are skipped so their content cannot be
    mistaken for list items.
    """
    markers: list[tuple[str, bool]] = []
    fence: tuple[str, int] | None = None
    for line in source.split("\n"):
        if fence is not None:
            char, length = fence
            if re.fullmatch(rf" {{0,3}}{re.escape(char)}{{{length},}}[ \t]*", line):
                fence = None
            continue

        opener = _FENCE_REGEX.match(line)
        if opener is not None:
            marker = opener.group(1)
            fence = (marker[0], len(marker))
            continue

        match = _MARKER_REGEX.match(line)
        if match is not None:
            marker = match.group(1)
            markers.append((marker, marker[0].isdigit()))
    return markers


def to_tokens(
    nodes: list[dict[str, Any]],
    source: str = "",
    preserve_markers: bool = False,
) -> list[Token]:
    """Convert a Mistune AST into Seed-style tokens."""
    cursor = _MarkerCursor(collect_source_markers(source) if preserve_markers else [])
    return [_convert_block(node, cursor, preserve_markers) for node in nodes]


def _convert_block(
    node: dict[str, Any],
    cursor: _MarkerCursor | None,
    preserve: bool,
    list_depth: int = 0,
) -> Token:
    node_type = node.get("type", "")
    attrs: dict[str, Any] = node.get("attrs") or {}

    if node_type == "paragraph":
        return Token("paragraph", tokens=_convert_inline(node.get("children", [])))

    if node_type == "block_text":
        return Token("text", tokens=_convert_inline(node.get("children", [])))

    if node_type == "heading":
        return Token(
            "heading",
            depth=int(attrs.get("level") or 1),
            tokens=_convert_inline(node.get("children", [])),
        )

    if node_type == "block_code":
        return _convert_code(node, attrs)

    if node_type == "thematic_break":
        return Token("hr")

    if node_type == "block_html":
        return Token("html", text=str(node.get("raw", "")))

    if node_type == "blank_line":
        return Token("space")

    if node_type == "list":
        ordered = bool(attrs.get("ordered"))
        # Source markers are only collected for top-level and one-level nested
        # lists; deeper or quoted lists fall back to normalized markers.
        active_cursor = cursor if list_depth <= 1 else None
        items = [
            _convert_list_item(item, ordered, active_cursor, preserve, list_depth)
            for item in node.get("children", [])
        ]
        return Token(
            "list",
            ordered=ordered,
            start=int(attrs.get("start") or 1),
            loose=not bool(node.get("tight", True)),
            items=items,
        )

    if node_type == "block_quote":
        # Quoted list markers are prefixed with ">" in the source, so they are
        # not collected: never consume top-level markers for a quoted list.
        return Token(
            "blockquote",
            tokens=[
                _convert_block(child, None, preserve, list_depth)
                for child in node.get("children", [])
            ],
        )

    if node_type == "table":
        return _convert_table(node)

    if node_type == "list_item":
        return _convert_list_item(node, False, cursor, preserve, list_depth)

    raw = node.get("raw")
    if isinstance(raw, str):
        return Token("text", text=html.unescape(raw))
    return Token("text")


def _convert_code(node: dict[str, Any], attrs: dict[str, Any]) -> Token:
    info = str(attrs.get("info") or "").strip()
    return Token(
        "code", text=str(node.get("raw", "")).removesuffix("\n"), lang=info or None
    )


def _convert_list_item(
    node: dict[str, Any],
    ordered: bool,
    cursor: _MarkerCursor | None,
    preserve: bool,
    list_depth: int,
) -> Token:
    attrs: dict[str, Any] = node.get("attrs") or {}
    task = node.get("type") == "task_list_item"
    marker = cursor.take(ordered) if preserve and cursor is not None else None
    children = [
        _convert_block(child, cursor, preserve, list_depth + 1)
        for child in node.get("children", [])
    ]
    return Token(
        "list_item",
        tokens=children,
        task=task,
        checked=bool(attrs.get("checked")) if task else False,
        marker=marker,
    )


def _convert_table(node: dict[str, Any]) -> Token:
    header: list[list[Token]] = []
    rows: list[list[list[Token]]] = []
    for child in node.get("children", []):
        child_type = child.get("type")
        if child_type == "table_head":
            header = [
                _convert_inline(cell.get("children", []))
                for cell in child.get("children", [])
            ]
        elif child_type == "table_body":
            rows = [
                [
                    _convert_inline(cell.get("children", []))
                    for cell in row.get("children", [])
                ]
                for row in child.get("children", [])
            ]
    return Token("table", header=header, rows=rows, raw=_table_raw(header, rows))


def _table_raw(header: list[list[Token]], rows: list[list[list[Token]]]) -> str:
    """Rebuild a source-like table for the ``too narrow`` fallback."""

    def plain_cells(cells: list[list[Token]]) -> str:
        return " | ".join(_plain_text(cell) for cell in cells)

    lines = [f"| {plain_cells(header)} |"]
    lines.append(f"| {' | '.join('---' for _ in header)} |")
    lines.extend(f"| {plain_cells(row)} |" for row in rows)
    return "\n".join(lines)


def _plain_text(tokens: list[Token]) -> str:
    parts: list[str] = []
    for token in tokens:
        if token.tokens:
            parts.append(_plain_text(token.tokens))
        else:
            parts.append(token.text)
    return "".join(parts)


def _convert_inline(nodes: list[dict[str, Any]], autolink: bool = True) -> list[Token]:
    tokens: list[Token] = []
    for node in nodes:
        node_type = node.get("type", "")
        children = node.get("children")

        if node_type == "text":
            text = html.unescape(str(node.get("raw", "")))
            if autolink:
                tokens.extend(_autolink(text))
            else:
                tokens.append(Token("text", text=text))

        elif node_type == "softbreak":
            tokens.append(Token("text", text="\n"))

        elif node_type == "linebreak":
            tokens.append(Token("br"))

        elif node_type == "strong":
            tokens.append(Token("strong", tokens=_convert_inline(children or [])))

        elif node_type == "emphasis":
            tokens.append(Token("em", tokens=_convert_inline(children or [])))

        elif node_type == "strikethrough":
            tokens.append(Token("del", tokens=_convert_inline(children or [])))

        elif node_type == "codespan":
            # Entities are not decoded inside code spans.
            tokens.append(Token("codespan", text=str(node.get("raw", ""))))

        elif node_type == "link":
            attrs: dict[str, Any] = node.get("attrs") or {}
            link_tokens = _convert_inline(children or [], autolink=False)
            tokens.append(
                Token(
                    "link",
                    text=_plain_text(link_tokens),
                    href=str(attrs.get("url") or ""),
                    tokens=link_tokens,
                )
            )

        elif node_type == "image":
            tokens.append(
                Token("image", text=_plain_text(_convert_inline(children or [])))
            )

        elif node_type == "inline_html":
            tokens.append(Token("html", text=str(node.get("raw", ""))))

        else:
            raw = node.get("raw")
            if isinstance(raw, str):
                tokens.append(Token("text", text=html.unescape(raw)))
    return tokens


def _autolink(text: str) -> list[Token]:
    matches = _LINKIFY.match(text) or []
    if not matches:
        return [Token("text", text=text)]

    tokens: list[Token] = []
    position = 0
    for match in matches:
        if match.index > position:
            tokens.append(Token("text", text=text[position : match.index]))
        label = text[match.index : match.last_index]
        tokens.append(
            Token(
                "link",
                text=label,
                href=match.url,
                tokens=[Token("text", text=label)],
            )
        )
        position = match.last_index
    if position < len(text):
        tokens.append(Token("text", text=text[position:]))
    return tokens

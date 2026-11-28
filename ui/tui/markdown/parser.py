"""Markdown parsing half of the markdown support.

Mistune replaces ``marked``. Two behaviors need explicit work:

* ``marked`` emits a ``space`` token for blank lines between top-level blocks;
  Mistune's list parser consumes those blank lines, so a subclass restores them
  for the block parser to emit again (otherwise lists lose their blank-line
  spacing, which ``render_list`` depends on).
* a partially streamed closing fence is trimmed so a code block does not shrink
  and flicker while the last fence character is still arriving.
"""

import re
from typing import Any, cast

from mistune.block_parser import BlockParser
from mistune.core import BlockState
from mistune.markdown import Markdown
from mistune.plugins import import_plugin

from .tokens import Token, to_tokens

_BLANK_LINE_RE = re.compile(r"[ \t\v\f]*\n?$")


class _BlockParser(BlockParser):
    """Block parser that keeps blank lines following a top-level list."""

    def parse_list(self, m: re.Match[str], state: BlockState) -> int:
        result = super().parse_list(m, state)
        if state.depth() != 0 or result != state.cursor:
            return result
        blank_start = _trailing_blank_line_start(state.src, m.start(), state.cursor)
        if blank_start is None:
            return result
        state.cursor = blank_start
        return blank_start


def _trailing_blank_line_start(src: str, start: int, end: int) -> int | None:
    lines: list[tuple[int, int]] = []
    position = start
    while position < end:
        line_end = src.find("\n", position)
        line_end = len(src) if line_end < 0 else line_end + 1
        lines.append((position, line_end))
        position = line_end

    while lines:
        line_start, line_end = lines[-1]
        if not _BLANK_LINE_RE.fullmatch(src[line_start:line_end]):
            break
        lines.pop()
    else:
        return None

    blank_start = lines[-1][1] if lines else start
    return blank_start if blank_start < end else None


_MARKDOWN = Markdown(
    renderer=None,
    block=_BlockParser(),
    plugins=[
        import_plugin("strikethrough"),
        import_plugin("table"),
        import_plugin("task_lists"),
    ],
)


def parse_markdown(text: str, preserve_markers: bool = False) -> list[Token]:
    """Parse markdown into Seed-style tokens.

    ``preserve_markers`` keeps the literal list markers of the source instead of
    normalizing them (``preserve_ordered_list_markers``).
    """
    nodes = cast(list[dict[str, Any]], _MARKDOWN(text))
    _trim_partial_closing_fences(nodes, text)
    return to_tokens(nodes, source=text, preserve_markers=preserve_markers)


def _trim_partial_closing_fences(nodes: list[dict[str, Any]], source: str) -> None:
    """Trim a streamed partial closing fence from the last code block."""
    token = nodes[-1] if nodes else None
    if token is None:
        return

    token_type = token.get("type")
    if token_type == "list":
        items = token.get("children") or []
        if items:
            _trim_partial_closing_fences(items[-1].get("children") or [], source)
        return
    if token_type == "block_quote":
        _trim_partial_closing_fences(token.get("children") or [], source)
        return
    if token_type != "block_code" or token.get("style") != "fenced":
        return

    marker = str(token.get("marker") or "")
    if len(marker) < 3:
        return

    source_tail = source.rstrip("\n")
    if not source_tail:
        return
    last_line = source_tail.split("\n")[-1]
    if not last_line or len(last_line) >= len(marker):
        return
    if last_line != marker[0] * len(last_line):
        return

    body = str(token.get("raw") or "").removesuffix("\n")
    if not body.endswith(last_line):
        return
    token["raw"] = body.removesuffix(last_line).removesuffix("\n")

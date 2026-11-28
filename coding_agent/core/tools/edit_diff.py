"""diff 行解析与 Myers 差分算法。"""

import asyncio
import errno
import os
import re
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, TypedDict

from .path_utils import resolve_to_cwd

LineEnding = Literal["\r\n", "\n"]

_LINE_SPLIT_RE = re.compile(r"[^\n]*\n|[^\n]+")
_FUZZY_SINGLE_QUOTES_RE = re.compile("[\u2018\u2019\u201a\u201b]")
_FUZZY_DOUBLE_QUOTES_RE = re.compile("[\u201c\u201d\u201e\u201f]")
_FUZZY_DASHES_RE = re.compile("[\u2010\u2011\u2012\u2013\u2014\u2015\u2212]")
_FUZZY_SPACES_RE = re.compile("[\u00a0\u2002-\u200a\u202f\u205f\u3000]")


_NODE_ERROR_CODES = {
    2: "ENOENT",
    13: "EACCES",
    17: "EEXIST",
    20: "ENOTDIR",
    21: "EISDIR",
    28: "ENOSPC",
    40: "ELOOP",
}


def node_error_code(error: BaseException) -> str | None:
    """Map a Python ``OSError.errno`` to the Node ``error.code`` string."""
    code = getattr(error, "errno", None)
    if code is None:
        return None
    return _NODE_ERROR_CODES.get(code, errno.errorcode.get(code, str(code)))


def detect_line_ending(content: str) -> LineEnding:
    crlf_idx = content.find("\r\n")
    lf_idx = content.find("\n")
    if lf_idx == -1:
        return "\n"
    if crlf_idx == -1:
        return "\n"
    return "\r\n" if crlf_idx < lf_idx else "\n"


def normalize_to_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def restore_line_endings(text: str, ending: LineEnding) -> str:
    return text.replace("\n", "\r\n") if ending == "\r\n" else text


def normalize_for_fuzzy_match(text: str) -> str:
    """Normalize for fuzzy matching: NFKC, trimmed lines, ASCII quotes/dashes/spaces."""
    lines = [line.rstrip() for line in unicodedata.normalize("NFKC", text).split("\n")]
    joined = "\n".join(lines)
    joined = _FUZZY_SINGLE_QUOTES_RE.sub("'", joined)
    joined = _FUZZY_DOUBLE_QUOTES_RE.sub('"', joined)
    joined = _FUZZY_DASHES_RE.sub("-", joined)
    return _FUZZY_SPACES_RE.sub(" ", joined)


def split_lines_with_endings(content: str) -> list[str]:
    return _LINE_SPLIT_RE.findall(content)


class LineSpan(TypedDict):
    start: int
    end: int


class MatchedEdit(TypedDict):
    editIndex: int
    matchIndex: int
    matchLength: int
    newText: str


class TextReplacement(TypedDict):
    matchIndex: int
    matchLength: int
    newText: str


def get_line_spans(content: str) -> list[LineSpan]:
    offset = 0
    spans: list[LineSpan] = []
    for line in split_lines_with_endings(content):
        spans.append(LineSpan(start=offset, end=offset + len(line)))
        offset += len(line)
    return spans


def get_replacement_line_range(
    lines: list[LineSpan], replacement: TextReplacement
) -> dict[str, int]:
    replacement_start = replacement["matchIndex"]
    replacement_end = replacement["matchIndex"] + replacement["matchLength"]

    start_line = -1
    for i, line in enumerate(lines):
        if line["start"] <= replacement_start < line["end"]:
            start_line = i
            break
    if start_line == -1:
        raise RuntimeError("Replacement range is outside the base content.")

    end_line = start_line
    while end_line < len(lines) and lines[end_line]["end"] < replacement_end:
        end_line += 1
    if end_line >= len(lines):
        raise RuntimeError("Replacement range is outside the base content.")

    return {"startLine": start_line, "endLine": end_line + 1}


def apply_replacements(
    content: str, replacements: Sequence[TextReplacement | MatchedEdit], offset: int = 0
) -> str:
    result = content
    for replacement in reversed(replacements):
        match_index = replacement["matchIndex"] - offset
        result = (
            result[:match_index]
            + replacement["newText"]
            + result[match_index + replacement["matchLength"] :]
        )
    return result


def apply_replacements_preserving_unchanged_lines(
    original_content: str,
    base_content: str,
    replacements: Sequence[TextReplacement | MatchedEdit],
) -> str:
    """Apply replacements matched on ``base_content`` while keeping original lines.

    Each replacement is widened to the lines it actually touches, those lines are
    rewritten from the normalized base, and all other lines are copied back from
    ``original_content``.
    """
    original_lines = split_lines_with_endings(original_content)
    base_lines = get_line_spans(base_content)
    if len(original_lines) != len(base_lines):
        raise RuntimeError(
            "Cannot preserve unchanged lines because the base content has a different line count."
        )

    groups: list[dict[str, object]] = []
    sorted_replacements = sorted(
        replacements, key=lambda replacement: replacement["matchIndex"]
    )
    for replacement in sorted_replacements:
        replacement_range = get_replacement_line_range(base_lines, replacement)
        current = groups[-1] if groups else None
        if current is not None and replacement_range["startLine"] < current["endLine"]:  # type: ignore[operator]
            current["endLine"] = max(current["endLine"], replacement_range["endLine"])  # type: ignore[type-var,operator]
            current["replacements"].append(replacement)  # type: ignore[union-attr]
            continue
        groups.append(
            {
                "startLine": replacement_range["startLine"],
                "endLine": replacement_range["endLine"],
                "replacements": [replacement],
            }
        )

    original_line_index = 0
    result = ""
    for group in groups:
        start_line = int(group["startLine"])  # type: ignore[arg-type]
        end_line = int(group["endLine"])  # type: ignore[arg-type]
        result += "".join(original_lines[original_line_index:start_line])

        group_start_offset = base_lines[start_line]["start"]
        group_end_offset = base_lines[end_line - 1]["end"]
        result += apply_replacements(
            base_content[group_start_offset:group_end_offset],
            group["replacements"],  # type: ignore[arg-type]
            group_start_offset,
        )
        original_line_index = end_line
    result += "".join(original_lines[original_line_index:])

    return result


class FuzzyMatchResult(TypedDict):
    found: bool
    index: int
    matchLength: int
    usedFuzzyMatch: bool
    contentForReplacement: str


class Edit(TypedDict):
    oldText: str
    newText: str


class AppliedEditsResult(TypedDict):
    baseContent: str
    newContent: str


def fuzzy_find_text(content: str, old_text: str) -> FuzzyMatchResult:
    """Find ``old_text`` in content, trying exact match first, then fuzzy match."""
    exact_index = content.find(old_text)
    if exact_index != -1:
        return FuzzyMatchResult(
            found=True,
            index=exact_index,
            matchLength=len(old_text),
            usedFuzzyMatch=False,
            contentForReplacement=content,
        )

    # Try fuzzy match - work entirely in normalized space.
    fuzzy_content = normalize_for_fuzzy_match(content)
    fuzzy_old_text = normalize_for_fuzzy_match(old_text)
    fuzzy_index = fuzzy_content.find(fuzzy_old_text)

    if fuzzy_index == -1:
        return FuzzyMatchResult(
            found=False,
            index=-1,
            matchLength=0,
            usedFuzzyMatch=False,
            contentForReplacement=content,
        )

    return FuzzyMatchResult(
        found=True,
        index=fuzzy_index,
        matchLength=len(fuzzy_old_text),
        usedFuzzyMatch=True,
        contentForReplacement=fuzzy_content,
    )


def strip_bom(content: str) -> dict[str, str]:
    """Strip the UTF-8 BOM if present; returns ``{bom, text}``."""
    if content.startswith("\ufeff"):
        return {"bom": "\ufeff", "text": content[1:]}
    return {"bom": "", "text": content}


def count_occurrences(content: str, old_text: str) -> int:
    fuzzy_content = normalize_for_fuzzy_match(content)
    fuzzy_old_text = normalize_for_fuzzy_match(old_text)
    return fuzzy_content.count(fuzzy_old_text)


def get_not_found_error(path: str, edit_index: int, total_edits: int) -> str:
    if total_edits == 1:
        return (
            f"Could not find the exact text in {path}. The old text must match exactly "
            "including all whitespace and newlines."
        )
    return (
        f"Could not find edits[{edit_index}] in {path}. The oldText must match exactly "
        "including all whitespace and newlines."
    )


def get_duplicate_error(
    path: str, edit_index: int, total_edits: int, occurrences: int
) -> str:
    if total_edits == 1:
        return (
            f"Found {occurrences} occurrences of the text in {path}. The text must be unique. "
            "Please provide more context to make it unique."
        )
    return (
        f"Found {occurrences} occurrences of edits[{edit_index}] in {path}. Each oldText must be unique. "
        "Please provide more context to make it unique."
    )


def get_empty_old_text_error(path: str, edit_index: int, total_edits: int) -> str:
    if total_edits == 1:
        return f"oldText must not be empty in {path}."
    return f"edits[{edit_index}].oldText must not be empty in {path}."


def get_no_change_error(path: str, total_edits: int) -> str:
    if total_edits == 1:
        return (
            f"No changes made to {path}. The replacement produced identical content. This might indicate "
            "an issue with special characters or the text not existing as expected."
        )
    return f"No changes made to {path}. The replacements produced identical content."


def apply_edits_to_normalized_content(
    normalized_content: str,
    edits: list[Edit],
    path: str,
) -> AppliedEditsResult:
    """Apply one or more exact-text replacements to LF-normalized content."""
    normalized_edits = [
        Edit(
            oldText=normalize_to_lf(edit["oldText"]),
            newText=normalize_to_lf(edit["newText"]),
        )
        for edit in edits
    ]

    for i, edit in enumerate(normalized_edits):
        if len(edit["oldText"]) == 0:
            raise RuntimeError(get_empty_old_text_error(path, i, len(normalized_edits)))

    initial_matches = [
        fuzzy_find_text(normalized_content, edit["oldText"])
        for edit in normalized_edits
    ]
    used_fuzzy_match = any(match["usedFuzzyMatch"] for match in initial_matches)
    replacement_base_content = (
        normalize_for_fuzzy_match(normalized_content)
        if used_fuzzy_match
        else normalized_content
    )

    matched_edits: list[MatchedEdit] = []
    for i, edit in enumerate(normalized_edits):
        match_result = fuzzy_find_text(replacement_base_content, edit["oldText"])
        if not match_result["found"]:
            raise RuntimeError(get_not_found_error(path, i, len(normalized_edits)))

        occurrences = count_occurrences(replacement_base_content, edit["oldText"])
        if occurrences > 1:
            raise RuntimeError(
                get_duplicate_error(path, i, len(normalized_edits), occurrences)
            )

        matched_edits.append(
            MatchedEdit(
                editIndex=i,
                matchIndex=match_result["index"],
                matchLength=match_result["matchLength"],
                newText=edit["newText"],
            )
        )

    matched_edits.sort(key=lambda matched: matched["matchIndex"])
    for i in range(1, len(matched_edits)):
        previous = matched_edits[i - 1]
        current = matched_edits[i]
        if previous["matchIndex"] + previous["matchLength"] > current["matchIndex"]:
            raise RuntimeError(
                f"edits[{previous['editIndex']}] and edits[{current['editIndex']}] overlap in {path}. "
                "Merge them into one edit or target disjoint regions."
            )

    base_content = normalized_content
    new_content = (
        apply_replacements_preserving_unchanged_lines(
            normalized_content, replacement_base_content, matched_edits
        )
        if used_fuzzy_match
        else apply_replacements(replacement_base_content, matched_edits)
    )

    if base_content == new_content:
        raise RuntimeError(get_no_change_error(path, len(normalized_edits)))

    return AppliedEditsResult(baseContent=base_content, newContent=new_content)


# ---------------------------------------------------------------------------
# Myers diff (line tokens) - stands in for the ``diff`` npm package
# ---------------------------------------------------------------------------

DiffOpTag = Literal["equal", "delete", "insert"]


def _myers_diff(a: list[str], b: list[str]) -> list[tuple[DiffOpTag, list[str]]]:
    """Compute a shortest edit script between ``a`` and ``b`` (Myers, greedy)."""
    n = len(a)
    m = len(b)
    max_d = n + m
    v: dict[int, int] = {1: 0}
    trace: list[dict[int, int]] = []

    for d in range(max_d + 1):
        trace.append(dict(v))
        for k in range(-d, d + 1, 2):
            if k == -d or (k != d and v.get(k - 1, -1) < v.get(k + 1, -1)):
                x = v.get(k + 1, 0)
            else:
                x = v.get(k - 1, 0) + 1
            y = x - k
            while x < n and y < m and a[x] == b[y]:
                x += 1
                y += 1
            v[k] = x
            if x >= n and y >= m:
                return _backtrack(trace, a, b, d)

    return [("equal", list(a))]


def _backtrack(
    trace: list[dict[int, int]], a: list[str], b: list[str], d: int
) -> list[tuple[DiffOpTag, list[str]]]:
    x = len(a)
    y = len(b)
    ops: list[tuple[DiffOpTag, list[str]]] = []  # collected backwards, one token each
    for dd in range(d, 0, -1):
        prev = trace[dd]
        k = x - y
        if k == -dd or (k != dd and prev.get(k - 1, -1) < prev.get(k + 1, -1)):
            prev_k = k + 1
        else:
            prev_k = k - 1
        prev_x = prev.get(prev_k, 0)
        prev_y = prev_x - prev_k
        while x > prev_x and y > prev_y:
            x -= 1
            y -= 1
            ops.append(("equal", [a[x]]))
        if dd > 0:
            if x == prev_x:
                y -= 1
                ops.append(("insert", [b[y]]))
            else:
                x -= 1
                ops.append(("delete", [a[x]]))
        x = prev_x
        y = prev_y
    while x > 0 and y > 0:
        x -= 1
        y -= 1
        ops.append(("equal", [a[x]]))
    ops.reverse()

    # Merge adjacent ops of the same tag.
    merged: list[tuple[DiffOpTag, list[str]]] = []
    for tag, tokens in ops:
        if merged and merged[-1][0] == tag:
            merged[-1][1].extend(tokens)
        else:
            merged.append((tag, list(tokens)))
    return merged


def _diff_lines(old_content: str, new_content: str) -> list[dict[str, object]]:
    """``Diff.diffLines`` equivalent: parts with ``value``/``added``/``removed``."""
    old_tokens = split_lines_with_endings(old_content)
    new_tokens = split_lines_with_endings(new_content)
    ops = _myers_diff(old_tokens, new_tokens)
    parts: list[dict[str, object]] = []
    for tag, tokens in ops:
        if not tokens:
            continue
        parts.append(
            {
                "value": "".join(tokens),
                "added": tag == "insert",
                "removed": tag == "delete",
                "count": len(tokens),
            }
        )
    return parts


def _format_range_unified(start: int, range_length: int) -> str:
    """Format a unified-diff range as ``start``, ``start,count`` or ``start,0``."""
    if range_length == 1:
        return str(start)
    return f"{start},{range_length}"


def _structured_patch(
    old_file_name: str,
    new_file_name: str,
    old_content: str,
    new_content: str,
    context_lines: int,
) -> str:
    """Render a unified patch (``Diff.createTwoFilesPatch`` with header-only names)."""
    old_tokens = split_lines_with_endings(old_content)
    new_tokens = split_lines_with_endings(new_content)
    ops = _myers_diff(old_tokens, new_tokens)

    # Flatten to unified-diff records, tracking how many old/new lines precede each.
    records: list[tuple[str, str, int, int]] = []  # (tag, text, old_before, new_before)
    old_before = 0
    new_before = 0
    for tag, tokens in ops:
        for token in tokens:
            records.append(
                (
                    {"equal": " ", "delete": "-", "insert": "+"}[tag],
                    token,
                    old_before,
                    new_before,
                )
            )
            if tag != "insert":
                old_before += 1
            if tag != "delete":
                new_before += 1

    change_indices = [index for index, record in enumerate(records) if record[0] != " "]
    output: list[str] = [f"--- {old_file_name}", f"+++ {new_file_name}"]
    if not change_indices:
        return "\n".join(output) + "\n"

    hunks: list[tuple[int, int]] = []
    for change_index in change_indices:
        if hunks and change_index - hunks[-1][1] <= context_lines * 2:
            hunks[-1] = (hunks[-1][0], change_index)
        else:
            hunks.append((change_index, change_index))

    for first, last in hunks:
        start = max(0, first - context_lines)
        end = min(len(records), last + context_lines + 1)
        hunk_records = records[start:end]
        old_count = sum(1 for record in hunk_records if record[0] != "+")
        new_count = sum(1 for record in hunk_records if record[0] != "-")
        old_start = hunk_records[0][2] + 1 if old_count > 0 else hunk_records[0][2]
        new_start = hunk_records[0][3] + 1 if new_count > 0 else hunk_records[0][3]
        output.append(
            f"@@ -{_format_range_unified(old_start, old_count)} +{_format_range_unified(new_start, new_count)} @@"
        )
        for tag, text, old_at, new_at in hunk_records:
            has_newline = text.endswith("\n")
            output.append(f"{tag}{text[:-1] if text.endswith(chr(10)) else text}")
            if not has_newline and (
                tag == "-"
                and old_at + 1 >= len(old_tokens)
                or tag == "+"
                and new_at + 1 >= len(new_tokens)
                or tag == " "
                and (old_at + 1 >= len(old_tokens) or new_at + 1 >= len(new_tokens))
            ):
                # GNU/jsdiff marker for a file that does not end with a newline.
                output.append("\\ No newline at end of file")

    return "\n".join(output) + "\n"


def generate_unified_patch(
    path: str, old_content: str, new_content: str, context_lines: int = 4
) -> str:
    """Generate a standard unified patch."""
    return _structured_patch(path, path, old_content, new_content, context_lines)


class EditDiffResult(TypedDict, total=False):
    diff: str
    firstChangedLine: int | None


class EditDiffError(TypedDict):
    error: str


def generate_diff_string(
    old_content: str,
    new_content: str,
    context_lines: int = 4,
) -> EditDiffResult:
    """Display-oriented diff with line numbers and context."""
    parts = _diff_lines(old_content, new_content)
    output: list[str] = []

    old_lines = old_content.split("\n")
    new_lines = new_content.split("\n")
    max_line_num = max(len(old_lines), len(new_lines))
    line_num_width = len(str(max_line_num))

    old_line_num = 1
    new_line_num = 1
    last_was_change = False
    first_changed_line: int | None = None

    for i, part in enumerate(parts):
        raw = str(part["value"]).split("\n")
        if raw and raw[-1] == "":
            raw.pop()

        if part["added"] or part["removed"]:
            # Capture the first changed line (in the new file)
            if first_changed_line is None:
                first_changed_line = new_line_num

            # Show the change
            for line in raw:
                if part["added"]:
                    line_num = str(new_line_num).rjust(line_num_width)
                    output.append(f"+{line_num} {line}")
                    new_line_num += 1
                else:
                    line_num = str(old_line_num).rjust(line_num_width)
                    output.append(f"-{line_num} {line}")
                    old_line_num += 1
            last_was_change = True
        else:
            # Context lines - only show a few before/after changes
            next_part_is_change = i < len(parts) - 1 and (
                parts[i + 1]["added"] or parts[i + 1]["removed"]
            )
            has_leading_change = last_was_change
            has_trailing_change = next_part_is_change

            if has_leading_change and has_trailing_change:
                if len(raw) <= context_lines * 2:
                    for line in raw:
                        line_num = str(old_line_num).rjust(line_num_width)
                        output.append(f" {line_num} {line}")
                        old_line_num += 1
                        new_line_num += 1
                else:
                    leading_lines = raw[:context_lines]
                    trailing_lines = raw[len(raw) - context_lines :]
                    skipped_lines = len(raw) - len(leading_lines) - len(trailing_lines)

                    for line in leading_lines:
                        line_num = str(old_line_num).rjust(line_num_width)
                        output.append(f" {line_num} {line}")
                        old_line_num += 1
                        new_line_num += 1

                    output.append(f" {' ' * line_num_width} ...")
                    old_line_num += skipped_lines
                    new_line_num += skipped_lines

                    for line in trailing_lines:
                        line_num = str(old_line_num).rjust(line_num_width)
                        output.append(f" {line_num} {line}")
                        old_line_num += 1
                        new_line_num += 1
            elif has_leading_change:
                shown_lines = raw[:context_lines]
                skipped_lines = len(raw) - len(shown_lines)

                for line in shown_lines:
                    line_num = str(old_line_num).rjust(line_num_width)
                    output.append(f" {line_num} {line}")
                    old_line_num += 1
                    new_line_num += 1

                if skipped_lines > 0:
                    output.append(f" {' ' * line_num_width} ...")
                    old_line_num += skipped_lines
                    new_line_num += skipped_lines
            elif has_trailing_change:
                skipped_lines = max(0, len(raw) - context_lines)
                if skipped_lines > 0:
                    output.append(f" {' ' * line_num_width} ...")
                    old_line_num += skipped_lines
                    new_line_num += skipped_lines

                for line in raw[skipped_lines:]:
                    line_num = str(old_line_num).rjust(line_num_width)
                    output.append(f" {line_num} {line}")
                    old_line_num += 1
                    new_line_num += 1
            else:
                # Skip these context lines entirely
                old_line_num += len(raw)
                new_line_num += len(raw)

            last_was_change = False

    return EditDiffResult(diff="\n".join(output), firstChangedLine=first_changed_line)


async def compute_edits_diff(
    path: str,
    edits: list[Edit],
    cwd: str,
) -> EditDiffResult | EditDiffError:
    """Compute the diff for one or more edit operations without applying them."""
    absolute_path = resolve_to_cwd(path, cwd)

    try:
        # Check if file exists and is readable
        try:
            if not os.access(absolute_path, os.R_OK):
                raise PermissionError(13, "Permission denied", absolute_path)
        except OSError as error:
            code = node_error_code(error) or "ENOENT"
            return EditDiffError(
                error=f"Could not edit file: {path}. Error code: {code}."
            )

        # Read the file
        raw_content = await asyncio.to_thread(
            Path(absolute_path).read_text, encoding="utf-8", errors="replace"
        )

        # Strip BOM before matching (the LLM won't include invisible BOM in old_text)
        content = strip_bom(raw_content)["text"]
        normalized_content = normalize_to_lf(content)
        applied = apply_edits_to_normalized_content(normalized_content, edits, path)

        # Generate the diff
        return generate_diff_string(applied["baseContent"], applied["newContent"])
    except Exception as err:  # noqa: BLE001 - mirrors the source's catch-all
        return EditDiffError(error=str(err))

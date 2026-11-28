"""Truncation/slicing helpers.

The functions operate on strings that may contain ANSI sequences. Escape
sequences never contribute to visible width; wide graphemes are never split.
"""

from dataclasses import dataclass

from .ansi import AnsiCodeTracker, extract_ansi_code
from .graphemes import graphemes
from .width import grapheme_width, is_printable_ascii, visible_width


@dataclass(frozen=True, slots=True)
class SliceResult:
    """A text fragment and its visible width in columns."""

    text: str
    width: int


@dataclass(frozen=True, slots=True)
class SegmentsResult:
    """Before/after fragments extracted for overlay compositing."""

    before: str
    before_width: int
    after: str
    after_width: int


def _truncate_fragment_to_width(text: str, max_width: int) -> SliceResult:
    """Clip a fragment to ``max_width`` without adding an ellipsis."""
    if max_width <= 0 or not text:
        return SliceResult("", 0)

    if is_printable_ascii(text):
        clipped = text[:max_width]
        return SliceResult(clipped, len(clipped))

    has_ansi = "\x1b" in text
    has_tabs = "\t" in text
    if not has_ansi and not has_tabs:
        parts: list[str] = []
        width = 0
        for segment in graphemes(text):
            segment_width = grapheme_width(segment)
            if width + segment_width > max_width:
                break
            parts.append(segment)
            width += segment_width
        return SliceResult("".join(parts), width)

    result = ""
    width = 0
    index = 0
    pending_ansi = ""

    while index < len(text):
        ansi = extract_ansi_code(text, index)
        if ansi is not None:
            pending_ansi += ansi.code
            index += ansi.length
            continue

        if text[index] == "\t":
            if width + 3 > max_width:
                break
            if pending_ansi:
                result += pending_ansi
                pending_ansi = ""
            result += "\t"
            width += 3
            index += 1
            continue

        end = index
        while end < len(text) and text[end] != "\t":
            if extract_ansi_code(text, end) is not None:
                break
            end += 1

        for segment in graphemes(text[index:end]):
            segment_width = grapheme_width(segment)
            if width + segment_width > max_width:
                return SliceResult(result, width)
            if pending_ansi:
                result += pending_ansi
                pending_ansi = ""
            result += segment
            width += segment_width
        index = end

    return SliceResult(result, width)


def _finalize_truncated_result(
    prefix: str,
    prefix_width: int,
    ellipsis: str,
    ellipsis_width: int,
    max_width: int,
    pad: bool,
) -> str:
    reset = "\x1b[0m"
    used_width = prefix_width + ellipsis_width
    result = f"{prefix}{reset}{ellipsis}{reset}" if ellipsis else f"{prefix}{reset}"
    if pad:
        result += " " * max(0, max_width - used_width)
    return result


def truncate_to_width(
    text: str,
    max_width: int,
    ellipsis: str = "...",
    pad: bool = False,
) -> str:
    """Truncate text to fit within ``max_width`` visible columns.

    An ellipsis is appended when text is clipped. When ``pad`` is true the
    result is padded with spaces to exactly ``max_width`` columns.
    """
    if max_width <= 0:
        return ""
    if not text:
        return " " * max_width if pad else ""

    ellipsis_width = visible_width(ellipsis)
    if ellipsis_width >= max_width:
        text_width = visible_width(text)
        if text_width <= max_width:
            return text + " " * (max_width - text_width) if pad else text

        clipped_ellipsis = _truncate_fragment_to_width(ellipsis, max_width)
        if clipped_ellipsis.width == 0:
            return " " * max_width if pad else ""
        return _finalize_truncated_result(
            "", 0, clipped_ellipsis.text, clipped_ellipsis.width, max_width, pad
        )

    if is_printable_ascii(text):
        if len(text) <= max_width:
            return text + " " * (max_width - len(text)) if pad else text
        target_width = max_width - ellipsis_width
        return _finalize_truncated_result(
            text[:target_width], target_width, ellipsis, ellipsis_width, max_width, pad
        )

    target_width = max_width - ellipsis_width
    result = ""
    pending_ansi = ""
    visible_so_far = 0
    kept_width = 0
    keep_contiguous_prefix = True
    overflowed = False
    exhausted_input = False
    has_ansi = "\x1b" in text
    has_tabs = "\t" in text

    if not has_ansi and not has_tabs:
        for segment in graphemes(text):
            width = grapheme_width(segment)
            if keep_contiguous_prefix and kept_width + width <= target_width:
                result += segment
                kept_width += width
            else:
                keep_contiguous_prefix = False
            visible_so_far += width
            if visible_so_far > max_width:
                overflowed = True
                break
        exhausted_input = not overflowed
    else:
        index = 0
        while index < len(text):
            ansi = extract_ansi_code(text, index)
            if ansi is not None:
                pending_ansi += ansi.code
                index += ansi.length
                continue

            if text[index] == "\t":
                if keep_contiguous_prefix and kept_width + 3 <= target_width:
                    if pending_ansi:
                        result += pending_ansi
                        pending_ansi = ""
                    result += "\t"
                    kept_width += 3
                else:
                    keep_contiguous_prefix = False
                    pending_ansi = ""
                visible_so_far += 3
                if visible_so_far > max_width:
                    overflowed = True
                    break
                index += 1
                continue

            end = index
            while end < len(text) and text[end] != "\t":
                if extract_ansi_code(text, end) is not None:
                    break
                end += 1

            for segment in graphemes(text[index:end]):
                width = grapheme_width(segment)
                if keep_contiguous_prefix and kept_width + width <= target_width:
                    if pending_ansi:
                        result += pending_ansi
                        pending_ansi = ""
                    result += segment
                    kept_width += width
                else:
                    keep_contiguous_prefix = False
                    pending_ansi = ""

                visible_so_far += width
                if visible_so_far > max_width:
                    overflowed = True
                    break
            if overflowed:
                break
            index = end
        exhausted_input = index >= len(text)

    if not overflowed and exhausted_input:
        return text + " " * max(0, max_width - visible_so_far) if pad else text

    return _finalize_truncated_result(
        result, kept_width, ellipsis, ellipsis_width, max_width, pad
    )


def slice_with_width(
    line: str,
    start_col: int,
    length: int,
    strict: bool = False,
) -> SliceResult:
    """Extract ``length`` visible columns starting at ``start_col``."""
    if length <= 0:
        return SliceResult("", 0)

    end_col = start_col + length
    result = ""
    result_width = 0
    current_col = 0
    index = 0
    pending_ansi = ""

    while index < len(line):
        ansi = extract_ansi_code(line, index)
        if ansi is not None:
            if start_col <= current_col < end_col:
                result += ansi.code
            elif current_col < start_col:
                pending_ansi += ansi.code
            index += ansi.length
            continue

        text_end = index
        while text_end < len(line) and extract_ansi_code(line, text_end) is None:
            text_end += 1

        for segment in graphemes(line[index:text_end]):
            width = grapheme_width(segment)
            in_range = start_col <= current_col < end_col
            fits = not strict or current_col + width <= end_col
            if in_range and fits:
                if pending_ansi:
                    result += pending_ansi
                    pending_ansi = ""
                result += segment
                result_width += width
            current_col += width
            if current_col >= end_col:
                break
        index = text_end
        if current_col >= end_col:
            break

    return SliceResult(result, result_width)


def slice_by_column(
    line: str,
    start_col: int,
    length: int,
    strict: bool = False,
) -> str:
    """Return :func:`slice_with_width`'s text only."""
    return slice_with_width(line, start_col, length, strict).text


_pooled_style_tracker = AnsiCodeTracker()


def extract_segments(
    line: str,
    before_end: int,
    after_start: int,
    after_len: int,
    strict_after: bool = False,
) -> SegmentsResult:
    """Extract before/after regions for overlay compositing in one pass."""
    before = ""
    before_width = 0
    after = ""
    after_width = 0
    current_col = 0
    index = 0
    pending_ansi_before = ""
    after_started = False
    after_end = after_start + after_len

    _pooled_style_tracker.clear()

    while index < len(line):
        ansi = extract_ansi_code(line, index)
        if ansi is not None:
            _pooled_style_tracker.process(ansi.code)
            if current_col < before_end:
                pending_ansi_before += ansi.code
            elif after_start <= current_col < after_end and after_started:
                after += ansi.code
            index += ansi.length
            continue

        text_end = index
        while text_end < len(line) and extract_ansi_code(line, text_end) is None:
            text_end += 1

        for segment in graphemes(line[index:text_end]):
            width = grapheme_width(segment)

            if current_col < before_end and current_col + width <= before_end:
                if pending_ansi_before:
                    before += pending_ansi_before
                    pending_ansi_before = ""
                before += segment
                before_width += width
            elif after_start <= current_col < after_end:
                fits = not strict_after or current_col + width <= after_end
                if fits:
                    if not after_started:
                        after += _pooled_style_tracker.get_active_codes()
                        after_started = True
                    after += segment
                    after_width += width

            current_col += width
            if (
                (current_col >= before_end)
                if after_len <= 0
                else (current_col >= after_end)
            ):
                break
        index = text_end
        if (
            (current_col >= before_end)
            if after_len <= 0
            else (current_col >= after_end)
        ):
            break

    return SegmentsResult(before, before_width, after, after_width)

"""ANSI helpers.

The upstream ``extract_ansi_code`` intentionally recognizes only the CSI
sequences used by the renderer (styles, erase, cursor movement) plus OSC and
APC sequences. Keeping that narrow contract matters for behavior parity: a
sequence such as ``CSI ?25l`` is emitted by the terminal driver but never
appears inside a measured component line.
"""

import re
from dataclasses import dataclass

_THAI_LAO_AM_REGEX = re.compile("[\u0e33\u0eb3]")
_THAI_LAO_AM_REPLACEMENTS = {"\u0e33": "\u0e4d\u0e32", "\u0eb3": "\u0ecd\u0eb2"}
_CSI_FINAL_BYTES = frozenset("mGKHJ")


@dataclass(frozen=True, slots=True)
class AnsiCode:
    """An extracted escape sequence and its length in code points."""

    code: str
    length: int


def normalize_terminal_output(text: str) -> str:
    """Normalize Thai/Lao AM vowels for stable differential repaint.

    Some terminals render precomposed AM vowels inconsistently while a line is
    being repainted. Their compatibility decompositions have the same cell
    width, so only the bytes sent to the terminal change, not editor content.
    """
    if _THAI_LAO_AM_REGEX.search(text) is None:
        return text
    return _THAI_LAO_AM_REGEX.sub(
        lambda match: _THAI_LAO_AM_REPLACEMENTS[match.group(0)], text
    )


def extract_ansi_code(text: str, pos: int) -> AnsiCode | None:
    """Extract a supported ANSI escape sequence starting at ``pos``.

    * CSI sequences ending in ``m/G/K/H/J``;
    * OSC sequences terminated by BEL or ST;
    * APC sequences terminated by BEL or ST.

    Incomplete prefixes and non-escape text return ``None``.
    """
    if pos >= len(text) or text[pos] != "\x1b":
        return None

    next_char = text[pos + 1] if pos + 1 < len(text) else ""
    if next_char == "[":
        end = pos + 2
        while end < len(text) and text[end] not in _CSI_FINAL_BYTES:
            end += 1
        if end < len(text):
            return AnsiCode(text[pos : end + 1], end + 1 - pos)
        return None

    if next_char in ("]", "_"):
        end = pos + 2
        while end < len(text):
            if text[end] == "\x07":
                return AnsiCode(text[pos : end + 1], end + 1 - pos)
            if text[end] == "\x1b" and end + 1 < len(text) and text[end + 1] == "\\":
                return AnsiCode(text[pos : end + 2], end + 2 - pos)
            end += 1
        return None

    return None


def strip_ansi(text: str) -> str:
    """Remove every ANSI sequence recognized by :func:`extract_ansi_code`.

    Unsupported or malformed sequences are preserved verbatim, matching the
    upstream renderer's behavior.
    """
    if "\x1b" not in text:
        return text

    result: list[str] = []
    index = 0
    while index < len(text):
        ansi = extract_ansi_code(text, index)
        if ansi is not None:
            index += ansi.length
            continue
        result.append(text[index])
        index += 1
    return "".join(result)


@dataclass(frozen=True, slots=True)
class ActiveHyperlink:
    """An open OSC 8 hyperlink, preserving its original terminator."""

    params: str
    url: str
    terminator: str


def parse_osc8_hyperlink(code: str) -> tuple[bool, ActiveHyperlink | None]:
    """Parse an OSC 8 sequence.

    Returns ``(is_osc8, hyperlink)``. ``hyperlink`` is ``None`` for a close
    sequence. A malformed OSC 8 sequence is reported as non-OSC8 so the caller
    leaves existing hyperlink state untouched, mirroring upstream.
    """
    if not code.startswith("\x1b]8;"):
        return False, None

    terminator = "\x07" if code.endswith("\x07") else "\x1b\\"
    body = code[4:-1] if terminator == "\x07" else code[4:-2]
    separator = body.find(";")
    if separator == -1:
        return False, None

    params = body[:separator]
    url = body[separator + 1 :]
    if not url:
        return True, None
    return True, ActiveHyperlink(params, url, terminator)


def format_osc8_hyperlink(hyperlink: ActiveHyperlink) -> str:
    """Encode an active hyperlink as an OSC 8 sequence."""
    return f"\x1b]8;{hyperlink.params};{hyperlink.url}{hyperlink.terminator}"


def format_osc8_close(terminator: str) -> str:
    """Encode an OSC 8 hyperlink close sequence."""
    return f"\x1b]8;;{terminator}"


class AnsiCodeTracker:
    """Track active SGR attributes and OSC 8 hyperlinks across line breaks.

    The tracker is stateful: call :meth:`process` for every extracted sequence in
    order, then use :meth:`get_active_codes` to reopen styling on a continuation
    line.
    """

    __slots__ = (
        "active_hyperlink",
        "bg_color",
        "blink",
        "bold",
        "dim",
        "fg_color",
        "hidden",
        "inverse",
        "italic",
        "strikethrough",
        "underline",
    )

    def __init__(self) -> None:
        """Create a tracker with no active attributes."""
        self.bold = False
        self.dim = False
        self.italic = False
        self.underline = False
        self.blink = False
        self.inverse = False
        self.hidden = False
        self.strikethrough = False
        self.fg_color: str | None = None
        self.bg_color: str | None = None
        self.active_hyperlink: ActiveHyperlink | None = None

    def process(self, ansi_code: str) -> None:
        is_osc8, hyperlink = parse_osc8_hyperlink(ansi_code)
        if is_osc8:
            self.active_hyperlink = hyperlink
            return

        if not ansi_code.endswith("m"):
            return

        match = re.match(r"\x1b\[([\d;]*)m", ansi_code)
        if match is None:
            return

        params = match.group(1)
        if params in ("", "0"):
            self.reset()
            return

        parts = params.split(";")
        index = 0
        while index < len(parts):
            try:
                code = int(parts[index])
            except ValueError:
                index += 1
                continue

            if code in (38, 48):
                if index + 2 < len(parts) and parts[index + 1] == "5":
                    color_code = f"{parts[index]};{parts[index + 1]};{parts[index + 2]}"
                    if code == 38:
                        self.fg_color = color_code
                    else:
                        self.bg_color = color_code
                    index += 3
                    continue
                if index + 4 < len(parts) and parts[index + 1] == "2":
                    color_code = ";".join(parts[index : index + 5])
                    if code == 38:
                        self.fg_color = color_code
                    else:
                        self.bg_color = color_code
                    index += 5
                    continue

            if code == 0:
                self.reset()
            elif code == 1:
                self.bold = True
            elif code == 2:
                self.dim = True
            elif code == 3:
                self.italic = True
            elif code == 4:
                self.underline = True
            elif code == 5:
                self.blink = True
            elif code == 7:
                self.inverse = True
            elif code == 8:
                self.hidden = True
            elif code == 9:
                self.strikethrough = True
            elif code == 21:
                self.bold = False
            elif code == 22:
                self.bold = False
                self.dim = False
            elif code == 23:
                self.italic = False
            elif code == 24:
                self.underline = False
            elif code == 25:
                self.blink = False
            elif code == 27:
                self.inverse = False
            elif code == 28:
                self.hidden = False
            elif code == 29:
                self.strikethrough = False
            elif code == 39:
                self.fg_color = None
            elif code == 49:
                self.bg_color = None
            elif 30 <= code <= 37 or 90 <= code <= 97:
                self.fg_color = str(code)
            elif 40 <= code <= 47 or 100 <= code <= 107:
                self.bg_color = str(code)
            index += 1

    def reset(self) -> None:
        self.bold = False
        self.dim = False
        self.italic = False
        self.underline = False
        self.blink = False
        self.inverse = False
        self.hidden = False
        self.strikethrough = False
        self.fg_color = None
        self.bg_color = None

    def clear(self) -> None:
        self.reset()
        self.active_hyperlink = None

    def get_active_codes(self) -> str:
        codes: list[str] = []
        if self.bold:
            codes.append("1")
        if self.dim:
            codes.append("2")
        if self.italic:
            codes.append("3")
        if self.underline:
            codes.append("4")
        if self.blink:
            codes.append("5")
        if self.inverse:
            codes.append("7")
        if self.hidden:
            codes.append("8")
        if self.strikethrough:
            codes.append("9")
        if self.fg_color:
            codes.append(self.fg_color)
        if self.bg_color:
            codes.append(self.bg_color)

        result = f"\x1b[{';'.join(codes)}m" if codes else ""
        if self.active_hyperlink is not None:
            result += format_osc8_hyperlink(self.active_hyperlink)
        return result

    def has_active_codes(self) -> bool:
        return any(
            (
                self.bold,
                self.dim,
                self.italic,
                self.underline,
                self.blink,
                self.inverse,
                self.hidden,
                self.strikethrough,
                self.fg_color is not None,
                self.bg_color is not None,
                self.active_hyperlink is not None,
            )
        )

    def get_line_end_reset(self) -> str:
        result = ""
        if self.underline:
            result += "\x1b[24m"
        if self.active_hyperlink is not None:
            result += format_osc8_close(self.active_hyperlink.terminator)
        return result


def update_tracker_from_text(text: str, tracker: AnsiCodeTracker) -> None:
    """Feed every recognized ANSI sequence in ``text`` to ``tracker``."""
    index = 0
    while index < len(text):
        ansi = extract_ansi_code(text, index)
        if ansi is not None:
            tracker.process(ansi.code)
            index += ansi.length
        else:
            index += 1

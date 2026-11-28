"""."""

import math
import re
from dataclasses import dataclass
from typing import Literal

TerminalColorScheme = Literal["dark", "light"]

_OSC11_BACKGROUND_COLOR_RESPONSE_PATTERN = re.compile(
    r"^\x1b\]11;([^\x07\x1b]*)(?:\x07|\x1b\\)\Z",
    re.IGNORECASE,
)
_COLOR_SCHEME_REPORT_PATTERN = re.compile(r"^\x1b\[\?997;(1|2)n\Z", re.IGNORECASE)

_HEX_CHANNEL_PATTERN = re.compile(r"[0-9a-f]+", re.IGNORECASE)
_HEX_6_PATTERN = re.compile(r"[0-9a-f]{6}", re.IGNORECASE)
_HEX_12_PATTERN = re.compile(r"[0-9a-f]{12}", re.IGNORECASE)
_RGB_PREFIX_PATTERN = re.compile(r"^rgba?:", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class RgbColor:
    """8-bit RGB color returned by an OSC 11 background color query."""

    r: int
    g: int
    b: int


def _hex_to_rgb(hex_value: str) -> RgbColor:
    normalized = hex_value.removeprefix("#")
    return RgbColor(
        r=int(normalized[0:2], 16),
        g=int(normalized[2:4], 16),
        b=int(normalized[4:6], 16),
    )


def _parse_osc_hex_channel(channel: str) -> int | None:
    if not _HEX_CHANNEL_PATTERN.fullmatch(channel):
        return None
    maximum = 16 ** len(channel) - 1
    if maximum <= 0:
        return None
    return math.floor((int(channel, 16) / maximum) * 255 + 0.5)


def is_osc11_background_color_response(data: str) -> bool:
    """Return whether ``data`` is a complete OSC 11 background color response."""
    return _OSC11_BACKGROUND_COLOR_RESPONSE_PATTERN.match(data) is not None


def parse_osc11_background_color(data: str) -> RgbColor | None:
    """Parse an OSC 11 background color response into 8-bit RGB."""
    match = _OSC11_BACKGROUND_COLOR_RESPONSE_PATTERN.match(data)
    if match is None:
        return None

    value = match.group(1).strip()
    if value.startswith("#"):
        hex_value = value[1:]
        if _HEX_6_PATTERN.fullmatch(hex_value):
            return _hex_to_rgb(value)
        if _HEX_12_PATTERN.fullmatch(hex_value):
            r = _parse_osc_hex_channel(hex_value[0:4])
            g = _parse_osc_hex_channel(hex_value[4:8])
            b = _parse_osc_hex_channel(hex_value[8:12])
            if r is None or g is None or b is None:
                return None
            return RgbColor(r=r, g=g, b=b)
        return None

    rgb_value = _RGB_PREFIX_PATTERN.sub("", value)
    channels = rgb_value.split("/")
    if len(channels) < 3:
        return None
    r = _parse_osc_hex_channel(channels[0])
    g = _parse_osc_hex_channel(channels[1])
    b = _parse_osc_hex_channel(channels[2])
    if r is None or g is None or b is None:
        return None
    return RgbColor(r=r, g=g, b=b)


def parse_terminal_color_scheme_report(data: str) -> TerminalColorScheme | None:
    """Parse a DSR 997 color scheme report (1 = dark, 2 = light)."""
    match = _COLOR_SCHEME_REPORT_PATTERN.match(data)
    if match is None:
        return None
    return "light" if match.group(1) == "2" else "dark"

"""Terminal image protocols, dimensions and capability detection."""

import base64
import math
import os
import random
import shutil
import subprocess
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO
from typing import Literal

from PIL import Image

type ImageProtocol = Literal["kitty", "iterm2"] | None

KITTY_PREFIX = "\x1b_G"
ITERM2_PREFIX = "\x1b]1337;File="


@dataclass(frozen=True, slots=True)
class CellDimensions:
    """Pixel size of one terminal cell."""

    width_px: int = 9
    height_px: int = 18


@dataclass(frozen=True, slots=True)
class ImageDimensions:
    """Pixel size of an image."""

    width_px: int
    height_px: int


@dataclass(frozen=True, slots=True)
class ImageRenderOptions:
    """Options accepted by :func:`render_image`."""

    max_width_cells: int | None = None
    max_height_cells: int | None = None
    preserve_aspect_ratio: bool | None = None
    # Kitty image ID. If provided, reuses/replaces existing image with this ID.
    image_id: int | None = None
    # Whether Kitty should apply its default cursor movement after placement.
    move_cursor: bool | None = None


@dataclass(frozen=True, slots=True)
class ImageRenderResult:
    """Terminal sequence plus the number of rows it occupies."""

    sequence: str
    rows: int
    image_id: int | None = None


@dataclass(frozen=True, slots=True)
class ImageCellSize:
    """Image size expressed in terminal cells."""

    columns: int
    rows: int


_cell_dimensions = CellDimensions()


def get_cell_dimensions() -> CellDimensions:
    """Return the cell dimensions last reported by the terminal."""
    return _cell_dimensions


def set_cell_dimensions(dims: CellDimensions) -> None:
    """Store cell dimensions reported by the terminal."""
    global _cell_dimensions
    _cell_dimensions = dims


def is_image_line(line: str) -> bool:
    """Return whether a rendered line carries an image escape sequence."""
    # Fast path: sequence at line start (single-row images).
    if line.startswith((KITTY_PREFIX, ITERM2_PREFIX)):
        return True
    # Slow path: sequence elsewhere (multi-row images have cursor-up prefix).
    return KITTY_PREFIX in line or ITERM2_PREFIX in line


def allocate_image_id() -> int:
    """Generate a random Kitty graphics image ID in ``[1, 0xfffffffe]``."""
    return random.randint(1, 0xFFFFFFFE)


def encode_kitty(
    base64_data: str,
    *,
    columns: int | None = None,
    rows: int | None = None,
    image_id: int | None = None,
    move_cursor: bool | None = None,
) -> str:
    """Encode an image for the Kitty graphics protocol, chunking the payload."""
    chunk_size = 4096

    params = ["a=T", "f=100", "q=2"]
    if move_cursor is False:
        params.append("C=1")
    if columns:
        params.append(f"c={columns}")
    if rows:
        params.append(f"r={rows}")
    if image_id:
        params.append(f"i={image_id}")

    joined = ",".join(params)
    if len(base64_data) <= chunk_size:
        return f"\x1b_G{joined};{base64_data}\x1b\\"

    chunks: list[str] = []
    offset = 0
    is_first = True
    while offset < len(base64_data):
        chunk = base64_data[offset : offset + chunk_size]
        is_last = offset + chunk_size >= len(base64_data)
        if is_first:
            chunks.append(f"\x1b_G{joined},m=1;{chunk}\x1b\\")
            is_first = False
        elif is_last:
            chunks.append(f"\x1b_Gm=0;{chunk}\x1b\\")
        else:
            chunks.append(f"\x1b_Gm=1;{chunk}\x1b\\")
        offset += chunk_size

    return "".join(chunks)


def delete_kitty_image(image_id: int) -> str:
    """Delete a Kitty graphics image by ID, freeing its data (``d=I``)."""
    return f"\x1b_Ga=d,d=I,i={image_id},q=2\x1b\\"


def encode_iterm2(
    base64_data: str,
    *,
    width: int | str | None = None,
    height: int | str | None = None,
    name: str | None = None,
    preserve_aspect_ratio: bool | None = None,
    inline: bool | None = None,
) -> str:
    """Encode an image for the iTerm2 inline image protocol (OSC 1337)."""
    params = [f"inline={0 if inline is False else 1}"]

    if width is not None:
        params.append(f"width={width}")
    if height is not None:
        params.append(f"height={height}")
    if name:
        name_base64 = base64.b64encode(name.encode()).decode()
        params.append(f"name={name_base64}")
    if preserve_aspect_ratio is False:
        params.append("preserveAspectRatio=0")

    return f"\x1b]1337;File={';'.join(params)}:{base64_data}\x07"


def calculate_image_cell_size(
    image_dimensions: ImageDimensions,
    max_width_cells: int,
    max_height_cells: int | None = None,
    cell_dimensions: CellDimensions | None = None,
) -> ImageCellSize:
    """Fit an image into a cell box, preserving its aspect ratio."""
    cell_dimensions = (
        cell_dimensions if cell_dimensions is not None else CellDimensions()
    )
    max_width = max(1, math.floor(max_width_cells))
    max_height = (
        None if max_height_cells is None else max(1, math.floor(max_height_cells))
    )
    image_width = max(1, image_dimensions.width_px)
    image_height = max(1, image_dimensions.height_px)

    width_scale = (max_width * cell_dimensions.width_px) / image_width
    height_scale = (
        width_scale
        if max_height is None
        else (max_height * cell_dimensions.height_px) / image_height
    )
    scale = min(width_scale, height_scale)

    scaled_width_px = image_width * scale
    scaled_height_px = image_height * scale
    columns = math.ceil(scaled_width_px / cell_dimensions.width_px)
    rows = math.ceil(scaled_height_px / cell_dimensions.height_px)

    return ImageCellSize(
        columns=max(1, min(max_width, columns)),
        rows=max(1, rows if max_height is None else min(max_height, rows)),
    )


def render_image(
    base64_data: str,
    image_dimensions: ImageDimensions,
    options: ImageRenderOptions | None = None,
) -> ImageRenderResult | None:
    """Encode an image for the detected protocol, or ``None`` if unsupported."""

    opts = options if options is not None else ImageRenderOptions()
    caps = get_capabilities()
    if caps.images is None:
        return None

    max_width = 80 if opts.max_width_cells is None else opts.max_width_cells
    size = calculate_image_cell_size(
        image_dimensions, max_width, opts.max_height_cells, get_cell_dimensions()
    )

    if caps.images == "kitty":
        sequence = encode_kitty(
            base64_data,
            columns=size.columns,
            rows=size.rows,
            image_id=opts.image_id,
            move_cursor=opts.move_cursor,
        )
        return ImageRenderResult(
            sequence=sequence, rows=size.rows, image_id=opts.image_id
        )

    if caps.images == "iterm2":
        preserve_aspect_ratio = (
            True if opts.preserve_aspect_ratio is None else opts.preserve_aspect_ratio
        )
        sequence = encode_iterm2(
            base64_data,
            width=size.columns,
            height="auto",
            preserve_aspect_ratio=preserve_aspect_ratio,
        )
        return ImageRenderResult(sequence=sequence, rows=size.rows)

    return None


def hyperlink(text: str, url: str) -> str:
    """Wrap ``text`` in an OSC 8 hyperlink sequence."""
    return f"\x1b]8;;{url}\x1b\\{text}\x1b]8;;\x1b\\"


def image_fallback(
    mime_type: str,
    dimensions: ImageDimensions | None = None,
    filename: str | None = None,
) -> str:
    """Return the plain-text placeholder shown when images cannot be rendered."""
    parts: list[str] = []
    if filename:
        parts.append(filename)
    parts.append(f"[{mime_type}]")
    if dimensions is not None:
        parts.append(f"{dimensions.width_px}x{dimensions.height_px}")
    return f"[Image: {' '.join(parts)}]"


_MIME_FORMATS = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/gif": "GIF",
    "image/webp": "WEBP",
}


def _decode_base64(base64_data: str) -> bytes | None:
    try:
        return base64.b64decode(base64_data)
    except ValueError:
        return None


def _read_dimensions(base64_data: str, expected_format: str) -> ImageDimensions | None:
    data = _decode_base64(base64_data)
    if data is None:
        return None

    try:
        with warnings.catch_warnings():
            # A decompression bomb warning is treated like corrupt input.
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as image:
                if image.format != expected_format:
                    return None
                width, height = image.size
    except (
        OSError,
        SyntaxError,
        ValueError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        return None

    if width <= 0 or height <= 0:
        return None
    return ImageDimensions(width_px=width, height_px=height)


def get_image_dimensions(base64_data: str, mime_type: str) -> ImageDimensions | None:
    """Read image dimensions for a supported mime type."""
    expected_format = _MIME_FORMATS.get(mime_type)
    if expected_format is None:
        return None
    return _read_dimensions(base64_data, expected_format)


@dataclass(frozen=True, slots=True)
class TerminalCapabilities:
    """Terminal feature flags detected from the environment."""

    images: ImageProtocol
    true_color: bool
    hyperlinks: bool


_cached_capabilities: TerminalCapabilities | None = None


def probe_tmux_hyperlinks() -> bool:
    """Return whether the attached tmux client forwards OSC 8 hyperlinks.

    tmux only re-emits hyperlinks when its ``client_termfeatures`` lists
    ``hyperlinks``. Never raises; any failure means "not forwarded".

    ponytail: this spawns ``tmux`` as a subprocess (upstream's default), so it is
    opt-in via ``detect_capabilities(probe_tmux_hyperlinks)`` rather than the
    default; enable it once a real tmux integration needs the extra fidelity.
    """
    if shutil.which("tmux") is None:
        return False
    try:
        result = subprocess.run(
            ["tmux", "display-message", "-p", "#{client_termfeatures}"],
            capture_output=True,
            text=True,
            timeout=0.25,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except OSError, subprocess.SubprocessError:
        return False
    if result.returncode != 0:
        return False
    return "hyperlinks" in (feature.strip() for feature in result.stdout.split(","))


def detect_capabilities(
    tmux_forwards_hyperlink: Callable[[], bool] | None = None,
) -> TerminalCapabilities:
    """Detect terminal capabilities from environment variables.

    ``tmux_forwards_hyperlink`` is consulted only under tmux. When omitted, tmux
    hyperlinks are reported as unavailable instead of spawning a probe; pass
    :func:`probe_tmux_hyperlinks` (or any callable) to opt in.
    """
    term_program = os.environ.get("TERM_PROGRAM", "").lower()
    terminal_emulator = os.environ.get("TERMINAL_EMULATOR", "").lower()
    term = os.environ.get("TERM", "").lower()
    color_term = os.environ.get("COLORTERM", "").lower()
    has_true_color_hint = color_term in ("truecolor", "24bit")

    def tmux_hyperlinks_forwarded() -> bool:
        if tmux_forwards_hyperlink is None:
            return False
        return tmux_forwards_hyperlink()

    # Emit OSC 8 hyperlinks only when tmux confirms it forwards.
    # Image protocols are unreliable under tmux, so leave `images` empty.
    if os.environ.get("TMUX") or term.startswith("tmux"):
        return TerminalCapabilities(
            images=None,
            true_color=has_true_color_hint,
            hyperlinks=tmux_hyperlinks_forwarded(),
        )

    # screen does not forward OSC 8 hyperlinks, so keep them off there.
    if term.startswith("screen"):
        return TerminalCapabilities(
            images=None, true_color=has_true_color_hint, hyperlinks=False
        )

    if os.environ.get("KITTY_WINDOW_ID") or term_program == "kitty":
        return TerminalCapabilities(images="kitty", true_color=True, hyperlinks=True)

    if (
        term_program == "ghostty"
        or "ghostty" in term
        or os.environ.get("GHOSTTY_RESOURCES_DIR")
    ):
        return TerminalCapabilities(images="kitty", true_color=True, hyperlinks=True)

    if os.environ.get("WEZTERM_PANE") or term_program == "wezterm":
        return TerminalCapabilities(images="kitty", true_color=True, hyperlinks=True)

    # Warp supports the Kitty graphics protocol and OSC 8 hyperlinks.
    if (
        term_program == "warpterminal"
        or os.environ.get("WARP_SESSION_ID")
        or os.environ.get("WARP_TERMINAL_SESSION_UUID")
    ):
        return TerminalCapabilities(images="kitty", true_color=True, hyperlinks=True)

    if os.environ.get("ITERM_SESSION_ID") or term_program == "iterm.app":
        return TerminalCapabilities(images="iterm2", true_color=True, hyperlinks=True)

    if os.environ.get("WT_SESSION"):
        return TerminalCapabilities(images=None, true_color=True, hyperlinks=True)

    if term_program == "vscode":
        return TerminalCapabilities(images=None, true_color=True, hyperlinks=True)

    if term_program == "alacritty":
        return TerminalCapabilities(images=None, true_color=True, hyperlinks=True)

    if terminal_emulator == "jetbrains-jediterm":
        return TerminalCapabilities(images=None, true_color=True, hyperlinks=False)

    # Unknown terminal: be conservative. OSC 8 is rendered invisibly as "just
    # text" on terminals that swallow it, which means the URL disappears from
    # the rendered output. Default to the legacy `text (url)` behavior unless we
    # have positively identified a hyperlink-capable terminal above.
    return TerminalCapabilities(
        images=None, true_color=has_true_color_hint, hyperlinks=False
    )


def get_capabilities() -> TerminalCapabilities:
    """Return the cached capabilities, detecting them on first use."""
    global _cached_capabilities
    if _cached_capabilities is None:
        _cached_capabilities = detect_capabilities()
    return _cached_capabilities

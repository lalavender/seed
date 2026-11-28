"""Terminal image protocol encoders and sizing helpers."""

import base64
import math
import random
from dataclasses import dataclass
from typing import Literal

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


def delete_all_kitty_images() -> str:
    """Delete all visible Kitty graphics images, freeing their data (``d=A``)."""
    return "\x1b_Ga=d,d=A,q=2\x1b\\"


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


def calculate_image_rows(
    image_dimensions: ImageDimensions,
    target_width_cells: int,
    cell_dimensions: CellDimensions | None = None,
) -> int:
    """Return how many terminal rows an image occupies at ``target_width_cells``."""
    return calculate_image_cell_size(
        image_dimensions, target_width_cells, None, cell_dimensions
    ).rows


def render_image(
    base64_data: str,
    image_dimensions: ImageDimensions,
    options: ImageRenderOptions | None = None,
) -> ImageRenderResult | None:
    """Encode an image for the detected protocol, or ``None`` if unsupported."""
    # Imported lazily: capabilities imports the shared dataclasses from this module.
    from .capabilities import get_capabilities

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

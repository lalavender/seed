"""Public image API."""

from .capabilities import (
    TerminalCapabilities,
    detect_capabilities,
    get_capabilities,
    probe_tmux_hyperlinks,
)
from .dimensions import get_image_dimensions
from .protocols import (
    CellDimensions,
    ImageCellSize,
    ImageDimensions,
    ImageProtocol,
    ImageRenderOptions,
    ImageRenderResult,
    allocate_image_id,
    calculate_image_cell_size,
    delete_kitty_image,
    encode_iterm2,
    encode_kitty,
    get_cell_dimensions,
    hyperlink,
    image_fallback,
    is_image_line,
    render_image,
    set_cell_dimensions,
)

__all__ = [
    "CellDimensions",
    "ImageCellSize",
    "ImageDimensions",
    "ImageProtocol",
    "ImageRenderOptions",
    "ImageRenderResult",
    "TerminalCapabilities",
    "allocate_image_id",
    "calculate_image_cell_size",
    "delete_kitty_image",
    "detect_capabilities",
    "encode_iterm2",
    "encode_kitty",
    "get_capabilities",
    "get_cell_dimensions",
    "get_image_dimensions",
    "hyperlink",
    "image_fallback",
    "is_image_line",
    "probe_tmux_hyperlinks",
    "render_image",
    "set_cell_dimensions",
]

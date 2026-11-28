"""Image dimension readers.

Container headers are read with Pillow (decision D5 in the plan) while keeping
the contract: return ``None`` for unknown mime types, mismatched formats,
corrupt or truncated data, and images that trip Pillow's decompression bomb
guard.
"""

import base64
import warnings
from io import BytesIO

from PIL import Image

from .protocols import ImageDimensions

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


def get_png_dimensions(base64_data: str) -> ImageDimensions | None:
    """Read PNG dimensions from base64 image data."""
    return _read_dimensions(base64_data, "PNG")


def get_jpeg_dimensions(base64_data: str) -> ImageDimensions | None:
    """Read JPEG dimensions from base64 image data."""
    return _read_dimensions(base64_data, "JPEG")


def get_gif_dimensions(base64_data: str) -> ImageDimensions | None:
    """Read GIF dimensions from base64 image data."""
    return _read_dimensions(base64_data, "GIF")


def get_webp_dimensions(base64_data: str) -> ImageDimensions | None:
    """Read WebP dimensions from base64 image data."""
    return _read_dimensions(base64_data, "WEBP")


def get_image_dimensions(base64_data: str, mime_type: str) -> ImageDimensions | None:
    """Read image dimensions for a supported mime type."""
    expected_format = _MIME_FORMATS.get(mime_type)
    if expected_format is None:
        return None
    return _read_dimensions(base64_data, expected_format)

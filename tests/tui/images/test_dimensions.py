"""Tests for image dimension parsing."""

import base64
from io import BytesIO

import pytest
from PIL import Image, features

from ui.tui.images import (
    get_gif_dimensions,
    get_image_dimensions,
    get_jpeg_dimensions,
    get_png_dimensions,
    get_webp_dimensions,
)
from ui.tui.images.protocols import ImageDimensions

_HAS_WEBP = features.check("webp")


def _base64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _encode(fmt: str, size: tuple[int, int] = (37, 19)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buffer, format=fmt)
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("fmt", "reader", "mime_type", "expected"),
    [
        ("PNG", get_png_dimensions, "image/png", ImageDimensions(37, 19)),
        ("JPEG", get_jpeg_dimensions, "image/jpeg", ImageDimensions(37, 19)),
        ("GIF", get_gif_dimensions, "image/gif", ImageDimensions(37, 19)),
        pytest.param(
            "WEBP",
            get_webp_dimensions,
            "image/webp",
            ImageDimensions(37, 19),
            marks=pytest.mark.skipif(
                not _HAS_WEBP, reason="Pillow was built without WebP support"
            ),
        ),
    ],
)
def test_reads_dimensions_per_format(fmt, reader, mime_type, expected):
    data = _base64(_encode(fmt))
    assert reader(data) == expected
    assert get_image_dimensions(data, mime_type) == expected


def test_dimensions_are_case_insensitive_only_for_bytes_not_mime():
    data = _base64(_encode("PNG"))
    assert get_image_dimensions(data, "image/PNG") is None


@pytest.mark.parametrize(
    "reader",
    [get_png_dimensions, get_jpeg_dimensions, get_gif_dimensions, get_webp_dimensions],
)
def test_corrupt_data_returns_none(reader):
    assert reader(_base64(b"not an image at all")) is None
    assert reader("") is None
    assert reader("!!!!") is None
    assert reader("A") is None


@pytest.mark.parametrize(
    ("fmt", "reader"),
    [
        ("PNG", get_png_dimensions),
        ("JPEG", get_jpeg_dimensions),
        ("GIF", get_gif_dimensions),
        pytest.param(
            "WEBP",
            get_webp_dimensions,
            marks=pytest.mark.skipif(
                not _HAS_WEBP, reason="Pillow was built without WebP support"
            ),
        ),
    ],
)
def test_truncated_data_returns_none(fmt, reader):
    data = _encode(fmt)
    # 12 bytes is below every supported container header.
    assert reader(_base64(data[:12])) is None


def test_format_mismatch_returns_none():
    png = _base64(_encode("PNG"))
    assert get_gif_dimensions(png) is None
    assert get_jpeg_dimensions(png) is None
    assert get_image_dimensions(png, "image/gif") is None
    assert get_image_dimensions(png, "image/jpeg") is None


def test_unsupported_mime_type_returns_none():
    png = _base64(_encode("PNG"))
    assert get_image_dimensions(png, "image/bmp") is None
    assert get_image_dimensions(png, "") is None


def test_decompression_bomb_warning_is_treated_as_corrupt(monkeypatch):
    data = _base64(_encode("PNG", (100, 100)))
    # 10_000 pixels: above MAX_IMAGE_PIXELS but below the error threshold.
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 6000)
    assert get_png_dimensions(data) is None


def test_decompression_bomb_error_returns_none(monkeypatch):
    data = _base64(_encode("PNG", (100, 100)))
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    assert get_png_dimensions(data) is None

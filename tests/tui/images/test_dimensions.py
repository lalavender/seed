"""Tests for image dimension parsing."""

import base64
from io import BytesIO

import pytest
from PIL import Image, features

from ui.tui.images import get_image_dimensions
from ui.tui.images.protocols import ImageDimensions

_HAS_WEBP = features.check("webp")


def _base64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _encode(fmt: str, size: tuple[int, int] = (37, 19)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buffer, format=fmt)
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("fmt", "mime_type"),
    [
        ("PNG", "image/png"),
        ("JPEG", "image/jpeg"),
        ("GIF", "image/gif"),
        pytest.param(
            "WEBP",
            "image/webp",
            marks=pytest.mark.skipif(
                not _HAS_WEBP, reason="Pillow was built without WebP support"
            ),
        ),
    ],
)
def test_reads_dimensions_per_format(fmt, mime_type):
    data = _base64(_encode(fmt))
    assert get_image_dimensions(data, mime_type) == ImageDimensions(37, 19)


def test_dimensions_are_case_insensitive_only_for_bytes_not_mime():
    data = _base64(_encode("PNG"))
    assert get_image_dimensions(data, "image/PNG") is None


@pytest.mark.parametrize(
    "mime_type", ["image/png", "image/jpeg", "image/gif", "image/webp"]
)
def test_corrupt_data_returns_none(mime_type):
    assert get_image_dimensions(_base64(b"not an image at all"), mime_type) is None
    assert get_image_dimensions("", mime_type) is None
    assert get_image_dimensions("!!!!", mime_type) is None
    assert get_image_dimensions("A", mime_type) is None


@pytest.mark.parametrize(
    ("fmt", "mime_type"),
    [
        ("PNG", "image/png"),
        ("JPEG", "image/jpeg"),
        ("GIF", "image/gif"),
        pytest.param(
            "WEBP",
            "image/webp",
            marks=pytest.mark.skipif(
                not _HAS_WEBP, reason="Pillow was built without WebP support"
            ),
        ),
    ],
)
def test_truncated_data_returns_none(fmt, mime_type):
    data = _encode(fmt)
    # 12 bytes is below every supported container header.
    assert get_image_dimensions(_base64(data[:12]), mime_type) is None


def test_format_mismatch_returns_none():
    png = _base64(_encode("PNG"))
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
    assert get_image_dimensions(data, "image/png") is None


def test_decompression_bomb_error_returns_none(monkeypatch):
    data = _base64(_encode("PNG", (100, 100)))
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    assert get_image_dimensions(data, "image/png") is None

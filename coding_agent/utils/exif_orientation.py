"""EXIF 方向处理。

源码通过 Photon 旋转/翻转原始 RGBA 缓冲区。Python 移植版从 JPEG/WebP
读取相同的方向标记，并用 Pillow 的 ``exif_transpose`` 执行等价操作。
"""

from typing import TYPE_CHECKING

try:  # pragma: no cover - 可选依赖是否可用
    from PIL import ImageOps as _ImageOps
except ImportError:  # pragma: no cover - 可选依赖缺失
    _ImageOps = None

if TYPE_CHECKING:
    from PIL.Image import Image

_ORIENTATION_TAG = 0x0112


def _read_orientation_from_tiff(bytes: bytearray | bytes, tiff_start: int) -> int:
    if tiff_start + 8 > len(bytes):
        return 1

    byte_order = (bytes[tiff_start] << 8) | bytes[tiff_start + 1]
    le = byte_order == 0x4949

    def read16(pos: int) -> int:
        if pos + 2 > len(bytes):
            return 0
        if le:
            return bytes[pos] | (bytes[pos + 1] << 8)
        return (bytes[pos] << 8) | bytes[pos + 1]

    def read32(pos: int) -> int:
        if pos + 4 > len(bytes):
            return 0
        if le:
            return (
                bytes[pos]
                | (bytes[pos + 1] << 8)
                | (bytes[pos + 2] << 16)
                | (bytes[pos + 3] << 24)
            )
        return (
            (bytes[pos] << 24)
            | (bytes[pos + 1] << 16)
            | (bytes[pos + 2] << 8)
            | bytes[pos + 3]
        ) & 0xFFFFFFFF

    ifd_offset = read32(tiff_start + 4)
    ifd_start = tiff_start + ifd_offset
    if ifd_start + 2 > len(bytes):
        return 1

    entry_count = read16(ifd_start)
    for index in range(entry_count):
        entry_pos = ifd_start + 2 + index * 12
        if entry_pos + 12 > len(bytes):
            return 1
        if read16(entry_pos) == _ORIENTATION_TAG:
            value = read16(entry_pos + 8)
            return value if 1 <= value <= 8 else 1

    return 1


def _has_exif_header(bytes: bytearray | bytes, offset: int) -> bool:
    return bytes[offset : offset + 6] == b"Exif\x00\x00"


def _find_jpeg_tiff_offset(bytes: bytearray | bytes) -> int:
    offset = 2
    while offset < len(bytes) - 1:
        if bytes[offset] != 0xFF:
            return -1
        marker = bytes[offset + 1]
        if marker == 0xFF:
            offset += 1
            continue
        if marker == 0xE1:
            if offset + 4 >= len(bytes):
                return -1
            segment_start = offset + 4
            if segment_start + 6 > len(bytes):
                return -1
            if not _has_exif_header(bytes, segment_start):
                return -1
            return segment_start + 6
        if offset + 4 > len(bytes):
            return -1
        length = (bytes[offset + 2] << 8) | bytes[offset + 3]
        offset += 2 + length
    return -1


def _find_webp_tiff_offset(bytes: bytearray | bytes) -> int:
    offset = 12
    while offset + 8 <= len(bytes):
        chunk_id = bytes[offset : offset + 4].decode("ascii", "replace")
        chunk_size = (
            bytes[offset + 4]
            | (bytes[offset + 5] << 8)
            | (bytes[offset + 6] << 16)
            | (bytes[offset + 7] << 24)
        )
        data_start = offset + 8
        if chunk_id == "EXIF":
            if data_start + chunk_size > len(bytes):
                return -1
            return (
                data_start + 6
                if chunk_size >= 6 and _has_exif_header(bytes, data_start)
                else data_start
            )
        offset = data_start + chunk_size + (chunk_size % 2)
    return -1


def get_exif_orientation(bytes: bytearray | bytes) -> int:
    """从 JPEG 或 WebP 字节中读取 EXIF 方向值（1-8）。"""
    tiff_offset = -1
    if len(bytes) >= 2 and bytes[0] == 0xFF and bytes[1] == 0xD8:
        tiff_offset = _find_jpeg_tiff_offset(bytes)
    elif len(bytes) >= 12 and bytes[0:4] == b"RIFF" and bytes[8:12] == b"WEBP":
        tiff_offset = _find_webp_tiff_offset(bytes)

    if tiff_offset == -1:
        return 1
    return _read_orientation_from_tiff(bytes, tiff_offset)


def apply_exif_orientation(image: Image, original_bytes: bytearray | bytes) -> Image:
    """按 EXIF 方向转置 Pillow 图像；未安装 Pillow 时原样返回。"""
    if _ImageOps is None:
        return image
    orientation = get_exif_orientation(original_bytes)
    if orientation == 1:
        return image
    try:
        current = image.getexif().get(_ORIENTATION_TAG)
        if current is None:
            image.getexif()[_ORIENTATION_TAG] = orientation
    except Exception:  # noqa: BLE001, S110 - EXIF 不可写时忽略
        pass
    return _ImageOps.exif_transpose(image)

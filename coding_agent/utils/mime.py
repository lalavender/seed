"""通过文件头字节识别受支持的图片 MIME 类型。"""

import asyncio
import struct

IMAGE_TYPE_SNIFF_BYTES = 4100
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def detect_supported_image_mime_type(buffer: bytes | bytearray) -> str | None:
    """识别 JPEG、PNG、GIF、WebP；不支持或动画 PNG 返回 ``None``。"""
    if _starts_with(buffer, b"\xff\xd8\xff"):
        return None if buffer[3] == 0xF7 else "image/jpeg"
    if _starts_with(buffer, PNG_SIGNATURE):
        return "image/png" if _is_png(buffer) and not _is_animated_png(buffer) else None
    if _starts_with_ascii(buffer, 0, "GIF"):
        return "image/gif"
    if _starts_with_ascii(buffer, 0, "RIFF") and _starts_with_ascii(buffer, 8, "WEBP"):
        return "image/webp"
    return None


def _read_sniff_bytes(file_path: str) -> bytes:
    with open(file_path, "rb") as file_handle:
        return file_handle.read(IMAGE_TYPE_SNIFF_BYTES)


async def detect_supported_image_mime_type_from_file(file_path: str) -> str | None:
    """读取文件头并识别图片类型，文件 IO 在线程中执行。"""
    buffer = await asyncio.to_thread(_read_sniff_bytes, file_path)
    return detect_supported_image_mime_type(buffer)


def _is_png(buffer: bytes | bytearray) -> bool:
    return (
        len(buffer) >= 16
        and _read_uint32_be(buffer, len(PNG_SIGNATURE)) == 13
        and _starts_with_ascii(buffer, 12, "IHDR")
    )


def _is_animated_png(buffer: bytes | bytearray) -> bool:
    offset = len(PNG_SIGNATURE)
    while offset + 8 <= len(buffer):
        chunk_length = _read_uint32_be(buffer, offset)
        chunk_type_offset = offset + 4
        if _starts_with_ascii(buffer, chunk_type_offset, "acTL"):
            return True
        if _starts_with_ascii(buffer, chunk_type_offset, "IDAT"):
            return False

        next_offset = offset + 8 + chunk_length + 4
        if next_offset <= offset or next_offset > len(buffer):
            return False
        offset = next_offset
    return False


def _read_uint32_be(buffer: bytes | bytearray, offset: int) -> int:
    return struct.unpack_from(">I", bytes(buffer[offset : offset + 4]).ljust(4, b"\0"))[
        0
    ]


def _starts_with(buffer: bytes | bytearray, values: bytes) -> bool:
    return bytes(buffer[: len(values)]) == values


def _starts_with_ascii(buffer: bytes | bytearray, offset: int, text: str) -> bool:
    return bytes(buffer[offset : offset + len(text)]) == text.encode("ascii")

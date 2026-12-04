"""图片格式、尺寸、缩放与 EXIF 辅助。"""

import asyncio
import base64
import math
import struct
from io import BytesIO
from typing import TYPE_CHECKING, TypedDict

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


try:  # pragma: no cover - 可选依赖是否可用
    from PIL import Image as _PILImage
except ImportError:  # pragma: no cover - 可选依赖缺失
    _PILImage = None


async def convert_to_png(base64_data: str, mime_type: str) -> dict[str, str] | None:
    """把 base64 图片转换为 PNG（Kitty 图形协议要求 ``f=100``）。"""
    if mime_type == "image/png":
        return {"data": base64_data, "mimeType": mime_type}

    if _PILImage is None:
        return None

    try:
        raw_bytes = base64.b64decode(base64_data)
        raw_image = _PILImage.open(BytesIO(raw_bytes))
        image = apply_exif_orientation(raw_image, raw_bytes)
        if image is not raw_image:
            raw_image.close()
        try:
            output = BytesIO()
            image.convert("RGBA").save(output, format="PNG")
            return {
                "data": base64.b64encode(output.getvalue()).decode("ascii"),
                "mimeType": "image/png",
            }
        finally:
            image.close()
    except Exception:  # noqa: BLE001 - 转换失败返回 None
        return None


try:  # pragma: no cover - 可选依赖是否可用
    from PIL import Image as _PILImage
except ImportError:  # pragma: no cover - 可选依赖缺失
    _PILImage = None

if TYPE_CHECKING:
    from PIL.Image import Image

DEFAULT_MAX_BYTES = 4.5 * 1024 * 1024  # 低于 Anthropic 5MB 限制的安全余量


class ImageResizeOptions(TypedDict, total=False):
    """缩放限制；字段名与调用方配置保持一致。"""

    maxWidth: int
    maxHeight: int
    maxBytes: float
    jpegQuality: int


class ResizedImage(TypedDict):
    """缩放结果；``data`` 为 base64 编码内容。"""

    data: str
    mimeType: str
    originalWidth: int
    originalHeight: int
    width: int
    height: int
    wasResized: bool


class _EncodedCandidate(TypedDict):
    data: str
    encodedSize: int
    mimeType: str


def _encode_candidate(buffer: bytes, mime_type: str) -> _EncodedCandidate:
    data = base64.b64encode(buffer).decode("ascii")
    return {
        "data": data,
        "encodedSize": len(data.encode("utf-8")),
        "mimeType": mime_type,
    }


def resize_image_in_process(
    input_bytes: bytes,
    mime_type: str,
    options: ImageResizeOptions | None = None,
) -> ResizedImage | None:
    """在进程内缩放；无法满足限制时返回 ``None``。"""
    max_width = int(options.get("maxWidth", 2000)) if options else 2000
    max_height = int(options.get("maxHeight", 2000)) if options else 2000
    max_bytes = (
        float(options.get("maxBytes", DEFAULT_MAX_BYTES))
        if options
        else DEFAULT_MAX_BYTES
    )
    jpeg_quality = int(options.get("jpegQuality", 80)) if options else 80

    input_base64_size = math.ceil(len(input_bytes) / 3) * 4

    if _PILImage is None:
        return None

    try:
        raw_image = _PILImage.open(BytesIO(input_bytes))
        image = apply_exif_orientation(raw_image, input_bytes)
        if image is not raw_image:
            raw_image.close()

        source_width, source_height = image.size
        format_name = mime_type.split("/")[1] if "/" in mime_type else "png"

        if (
            source_width <= max_width
            and source_height <= max_height
            and input_base64_size < max_bytes
        ):
            result: ResizedImage = {
                "data": base64.b64encode(input_bytes).decode("ascii"),
                "mimeType": mime_type or f"image/{format_name}",
                "originalWidth": source_width,
                "originalHeight": source_height,
                "width": source_width,
                "height": source_height,
                "wasResized": False,
            }
            image.close()
            return result

        target_width = source_width
        target_height = source_height
        if target_width > max_width:
            target_height = round((target_height * max_width) / target_width)
            target_width = max_width
        if target_height > max_height:
            target_width = round((target_width * max_height) / target_height)
            target_height = max_height

        def try_encodings(
            width: int, height: int, jpeg_qualities: list[int]
        ) -> list[_EncodedCandidate]:
            resized = image.resize((max(1, width), max(1, height)))
            try:
                candidates: list[_EncodedCandidate] = [
                    _encode_candidate(_to_png(resized), "image/png")
                ]
                for quality in jpeg_qualities:
                    candidates.append(
                        _encode_candidate(_to_jpeg(resized, quality), "image/jpeg")
                    )
                return candidates
            finally:
                resized.close()

        quality_steps = list(dict.fromkeys([jpeg_quality, 85, 70, 55, 40]))
        current_width, current_height = target_width, target_height
        try:
            while True:
                candidates = try_encodings(current_width, current_height, quality_steps)
                for candidate in candidates:
                    if candidate["encodedSize"] < max_bytes:
                        return {
                            "data": candidate["data"],
                            "mimeType": candidate["mimeType"],
                            "originalWidth": source_width,
                            "originalHeight": source_height,
                            "width": current_width,
                            "height": current_height,
                            "wasResized": True,
                        }
                if current_width == 1 and current_height == 1:
                    break
                next_width = (
                    1
                    if current_width == 1
                    else max(1, math.floor(current_width * 0.75))
                )
                next_height = (
                    1
                    if current_height == 1
                    else max(1, math.floor(current_height * 0.75))
                )
                if next_width == current_width and next_height == current_height:
                    break
                current_width, current_height = next_width, next_height
            return None
        finally:
            image.close()
    except Exception:  # noqa: BLE001 - 缩放失败返回 None
        return None


def _to_png(image: Image) -> bytes:
    output = BytesIO()
    image.convert("RGBA").save(output, format="PNG")
    return output.getvalue()


def _to_jpeg(image: Image, quality: int) -> bytes:
    output = BytesIO()
    image.convert("RGB").save(output, format="JPEG", quality=quality)
    return output.getvalue()


async def resize_image(
    input_bytes: bytes, mime_type: str, options: ImageResizeOptions | None = None
) -> ResizedImage | None:
    """缩放图片；无法满足限制时返回 ``None``。"""
    return await asyncio.to_thread(
        resize_image_in_process, input_bytes, mime_type, options
    )


def format_dimension_note(result: ResizedImage) -> str | None:
    """图片被缩放时返回坐标映射说明，否则返回 ``None``。"""
    if not result["wasResized"]:
        return None
    scale = result["originalWidth"] / result["width"]
    return (
        f"[Image: original {result['originalWidth']}x{result['originalHeight']}, "
        f"displayed at {result['width']}x{result['height']}. "
        f"Multiply coordinates by {scale:.2f} to map to original image.]"
    )

"""缩放图片以适配 provider 限制。

Photon 由 Pillow 替代；策略与限制保持不变：先适配最大尺寸，在 PNG/JPEG
之间取较小者，再降低 JPEG 质量并逐级缩小，直到 base64 载荷小于 ``maxBytes``。
"""

import base64
import math
from io import BytesIO
from typing import TYPE_CHECKING, TypedDict

try:  # pragma: no cover - 可选依赖是否可用
    from PIL import Image as _PILImage
except ImportError:  # pragma: no cover - 可选依赖缺失
    _PILImage = None

if TYPE_CHECKING:
    from PIL.Image import Image

from .exif_orientation import apply_exif_orientation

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

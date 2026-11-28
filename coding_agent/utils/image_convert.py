"""把图片转换为 PNG，供终端图形协议使用。"""

import base64
from io import BytesIO

try:  # pragma: no cover - 可选依赖是否可用
    from PIL import Image as _PILImage
except ImportError:  # pragma: no cover - 可选依赖缺失
    _PILImage = None

from .exif_orientation import apply_exif_orientation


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

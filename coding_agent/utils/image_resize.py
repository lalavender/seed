"""在线程中缩放图片，避免阻塞 TUI 事件循环。

Pillow 在进程内运行；公开函数保持异步契约，并通过 ``asyncio.to_thread``
把 CPU 工作移出事件循环。
"""

import asyncio

from .image_resize_core import ImageResizeOptions, ResizedImage, resize_image_in_process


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

"""Earendil 公告组件。"""

import base64

from coding_agent.app_config import get_bundled_interactive_asset_path
from coding_agent.theme import theme
from ui.tui import Container, Image, ImageOptions, ImageTheme, Spacer, Text

from ...output_layout import get_output_pad
from ..layout.dynamic_border import DynamicBorder

BLOG_URL = "https://mariozechner.at/posts/2026-04-08-ive-sold-out/"
IMAGE_FILENAME = "clankolas.png"

cached_image_base64: str | None = None
attempted_image_load = False


def load_image_base64() -> str | None:
    """读取并缓存公告图片的 base64；资源缺失时返回 ``None``。"""
    global cached_image_base64, attempted_image_load

    if attempted_image_load:
        return cached_image_base64

    attempted_image_load = True
    try:
        with open(get_bundled_interactive_asset_path(IMAGE_FILENAME), "rb") as file:
            cached_image_base64 = base64.b64encode(file.read()).decode("ascii")
    except Exception:  # noqa: BLE001 - mirrors the source's catch
        cached_image_base64 = None
    return cached_image_base64


class EarendilAnnouncementComponent(Container):
    """展示 Earendil 公告、链接与配图。"""

    def __init__(self) -> None:
        super().__init__()

        self.add_child(DynamicBorder(lambda text: theme.fg("accent", text)))
        self.add_child(
            Text(
                theme.bold(theme.fg("accent", "seed has joined Earendil")),
                get_output_pad(),
                0,
            )
        )
        self.add_child(Spacer(1))
        self.add_child(
            Text(theme.fg("muted", "Read the blog post:"), get_output_pad(), 0)
        )
        self.add_child(Text(theme.fg("mdLink", BLOG_URL), get_output_pad(), 0))
        self.add_child(Spacer(1))

        image_base64 = load_image_base64()
        if image_base64:
            self.add_child(
                Image(
                    image_base64,
                    "image/png",
                    ImageTheme(fallback_color=lambda text: theme.fg("muted", text)),
                    ImageOptions(max_width_cells=56, filename=IMAGE_FILENAME),
                )
            )
            self.add_child(Spacer(1))

        self.add_child(DynamicBorder(lambda text: theme.fg("accent", text)))

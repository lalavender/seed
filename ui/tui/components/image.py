"""Terminal image component backed by Kitty or iTerm2 graphics."""

import math
from collections.abc import Callable
from dataclasses import dataclass

from ..component import Component
from ..images import (
    ImageDimensions,
    ImageRenderOptions,
    allocate_image_id,
    get_capabilities,
    get_cell_dimensions,
    get_image_dimensions,
    image_fallback,
    render_image,
)


@dataclass(slots=True)
class ImageTheme:
    """Theme callbacks for the text fallback."""

    fallback_color: Callable[[str], str]


@dataclass(slots=True)
class ImageOptions:
    """Size limits, filename, and image id for rendering."""

    max_width_cells: int | None = None
    max_height_cells: int | None = None
    filename: str | None = None
    image_id: int | None = None


class Image(Component):
    """Terminal image rendered through Kitty or iTerm2 graphics protocols."""

    def __init__(
        self,
        base64_data: str,
        mime_type: str,
        theme: ImageTheme,
        options: ImageOptions | None = None,
        dimensions: ImageDimensions | None = None,
    ) -> None:
        """Create an image component from base64 data and its mime type."""
        self.base64_data = base64_data
        self.mime_type = mime_type
        self.theme = theme
        self.options = options or ImageOptions()
        self.dimensions = (
            dimensions
            or get_image_dimensions(base64_data, mime_type)
            or ImageDimensions(width_px=800, height_px=600)
        )
        self.image_id = self.options.image_id
        self._cachedLines: list[str] | None = None
        self._cachedWidth: int | None = None

    def get_image_id(self) -> int | None:
        return self.image_id

    def invalidate(self) -> None:
        self._cachedLines = None
        self._cachedWidth = None

    def render(self, width: int) -> list[str]:
        if self._cachedLines is not None and self._cachedWidth == width:
            return self._cachedLines

        max_width = max(1, min(width - 2, self.options.max_width_cells or 60))
        cell_dimensions = get_cell_dimensions()
        default_max_height = max(
            1,
            math.ceil(
                (max_width * cell_dimensions.width_px) / cell_dimensions.height_px
            ),
        )
        max_height = self.options.max_height_cells or default_max_height

        caps = get_capabilities()
        lines: list[str]
        if caps.images:
            if caps.images == "kitty" and self.image_id is None:
                self.image_id = allocate_image_id()
            result = render_image(
                self.base64_data,
                self.dimensions,
                ImageRenderOptions(
                    max_width_cells=max_width,
                    max_height_cells=max_height,
                    image_id=self.image_id,
                    move_cursor=False,
                ),
            )
            if result is not None:
                if result.image_id is not None:
                    self.image_id = result.image_id
                if caps.images == "kitty":
                    lines = [result.sequence, *([""] * (result.rows - 1))]
                else:
                    lines = [""] * (result.rows - 1)
                    row_offset = result.rows - 1
                    move_up = f"\x1b[{row_offset}A" if row_offset > 0 else ""
                    lines.append(move_up + result.sequence)
            else:
                fallback = image_fallback(
                    self.mime_type, self.dimensions, self.options.filename
                )
                lines = [self.theme.fallback_color(fallback)]
        else:
            fallback = image_fallback(
                self.mime_type, self.dimensions, self.options.filename
            )
            lines = [self.theme.fallback_color(fallback)]

        self._cachedLines = lines
        self._cachedWidth = width
        return lines

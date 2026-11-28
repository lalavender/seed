"""TUI integration with terminal images (M6-06)."""

import asyncio

from ui.tui.component import CURSOR_MARKER  # noqa: F401 - imported by parity checks
from ui.tui.components.image import Image, ImageOptions, ImageTheme
from ui.tui.images import (
    CellDimensions,
    ImageDimensions,
    TerminalCapabilities,
    is_image_line,
    reset_capabilities_cache,
    set_capabilities,
    set_cell_dimensions,
)
from ui.tui.terminals.virtual import VirtualTerminal
from ui.tui.tui import TUI

PNG_BASE64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
    "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class ImageLines:
    def __init__(self, lines: list[str]) -> None:
        self.lines = lines

    def render(self, width: int) -> list[str]:
        return self.lines

    def invalidate(self) -> None:
        pass


def use_kitty() -> None:
    set_capabilities(
        TerminalCapabilities(images="kitty", true_color=True, hyperlinks=True)
    )
    set_cell_dimensions(CellDimensions(width_px=10, height_px=10))


def test_image_component_returns_kitty_sequence_and_rows():
    use_kitty()
    try:
        image = Image(
            PNG_BASE64,
            "image/png",
            ImageTheme(fallback_color=lambda text: text),
            ImageOptions(max_width_cells=4),
            ImageDimensions(width_px=40, height_px=20),
        )
        lines = image.render(40)
        assert "\x1b_G" in lines[0]
        assert all(line == "" for line in lines[1:])
        assert image.get_image_id() is not None
    finally:
        reset_capabilities_cache()


def test_kitty_image_rows_are_reserved_and_cursor_returns():
    async def scenario() -> None:
        use_kitty()
        try:
            terminal = VirtualTerminal(40, 5)
            tui = TUI(terminal)
            image = Image(
                PNG_BASE64,
                "image/png",
                ImageTheme(fallback_color=lambda text: text),
                ImageOptions(max_width_cells=4),
                ImageDimensions(width_px=40, height_px=20),
            )
            component = ImageLines(image.render(40))
            tui.add_child(component)
            tui.start()
            await asyncio.sleep(0.05)
            output = terminal.output
            assert "\x1b_G" in output
            assert "\x1b[?2026h" in output
            tui.stop()
        finally:
            reset_capabilities_cache()

    asyncio.run(scenario())


def test_removed_kitty_image_id_is_deleted_on_change():
    use_kitty()
    try:
        terminal = VirtualTerminal(40, 5)
        tui = TUI(terminal)
        image = Image(
            PNG_BASE64,
            "image/png",
            ImageTheme(fallback_color=lambda text: text),
            ImageOptions(max_width_cells=4, image_id=1234),
            ImageDimensions(width_px=40, height_px=20),
        )
        first_lines = image.render(40)
        component = ImageLines(first_lines)
        tui.add_child(component)
        tui.do_render()
        component.lines = ["plain"]
        tui.do_render()
        assert "i=1234" in terminal.output
        assert "a=d" in terminal.output
    finally:
        reset_capabilities_cache()


def test_image_fallback_without_capabilities():
    set_capabilities(
        TerminalCapabilities(images=None, true_color=True, hyperlinks=True)
    )
    image = Image(
        PNG_BASE64,
        "image/png",
        ImageTheme(fallback_color=lambda text: f"[{text}]"),
        ImageOptions(filename="cat.png"),
        ImageDimensions(width_px=10, height_px=10),
    )
    lines = image.render(40)
    assert lines[0].startswith("[")
    assert "cat.png" in lines[0]
    assert not is_image_line(lines[0])

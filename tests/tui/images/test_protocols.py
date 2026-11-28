"""Tests for image protocol helpers."""

import pytest

from ui.tui.images import (
    CellDimensions,
    ImageCellSize,
    ImageDimensions,
    ImageRenderOptions,
    TerminalCapabilities,
    calculate_image_cell_size,
    calculate_image_rows,
    get_cell_dimensions,
    hyperlink,
    image_fallback,
    is_image_line,
    render_image,
    reset_capabilities_cache,
    set_capabilities,
    set_cell_dimensions,
)


@pytest.fixture(autouse=True)
def _reset_image_state():
    reset_capabilities_cache()
    set_cell_dimensions(CellDimensions())
    yield
    reset_capabilities_cache()
    set_cell_dimensions(CellDimensions())


def _set_images(images: str | None) -> None:
    set_capabilities(
        TerminalCapabilities(images=images, true_color=True, hyperlinks=True)
    )


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # iTerm2 protocol.
        ("\x1b]1337;File=size=100,100;inline=1:base64encodeddata==\x07", True),
        (
            "Some text \x1b]1337;File=size=100,100;inline=1:base64data==\x07 more text",
            True,
        ),
        (
            "Text before image...\x1b]1337;File=inline=1:verylongbase64data==...text after",
            True,
        ),
        ("Regular text ending with \x1b]1337;File=inline=1:base64data==\x07", True),
        ("\x1b]1337;File=:\x07", True),
        # Kitty protocol.
        ("\x1b_Ga=T,f=100,t=f,d=base64data...\x1b\\\x1b_Gm=i=1;\x1b\\", True),
        ("Output: \x1b_Ga=T,f=100;data...\x1b\\\x1b_Gm=i=1;\x1b\\", True),
        ("  \x1b_Ga=T,f=100...\x1b\\\x1b_Gm=i=1;\x1b\\  ", True),
        # Mixed content.
        (
            "Kitty: \x1b_Ga=T...\x1b\\\x1b_Gm=i=1;\x1b\\ iTerm2: \x1b]1337;File=inline=1:data==\x07",
            True,
        ),
        ("Start \x1b]1337;File=img1==\x07 middle \x1b]1337;File=img2==\x07 end", True),
        ("\x1b[31mError output \x1b]1337;File=inline=1:image==\x07", True),
        ("\x1b_Ga=T,f=100:data...\x1b\\\x1b_Gm=i=1;\x1b\\\x1b[0m reset", True),
        # Negative cases.
        ("This is just a regular text line without any escape sequences", False),
        ("\x1b[31mRed text\x1b[0m and \x1b[32mgreen text\x1b[0m", False),
        ("\x1b[1A\x1b[2KLine cleared and moved up", False),
        ("Some text with ]1337;File but missing ESC at start", False),
        ("Some text with _G but missing ESC at start", False),
        ("", False),
        ("\n", False),
        ("\n\n", False),
        ("/path/to/File_1337_backup/image.jpg", False),
    ],
)
def test_is_image_line(line, expected):
    assert is_image_line(line) is expected


def test_is_image_line_detects_sequence_in_very_long_line():
    long_line = (
        "Text prefix \x1b]1337;File=size=800,600;inline=1:"
        + "A" * 100 * 3000
        + " suffix"
    )
    assert len(long_line) > 300_000
    assert is_image_line(long_line)


def test_hyperlink_wraps_text_in_osc8():
    assert hyperlink("click me", "https://example.com") == (
        "\x1b]8;;https://example.com\x1b\\click me\x1b]8;;\x1b\\"
    )


def test_hyperlink_preserves_ansi_styling():
    styled = "\x1b[4m\x1b[34mclick me\x1b[0m"
    result = hyperlink(styled, "https://example.com")
    assert result.startswith("\x1b]8;;https://example.com\x1b\\")
    assert styled in result
    assert result.endswith("\x1b]8;;\x1b\\")


def test_hyperlink_works_with_empty_text_and_file_uri():
    assert (
        hyperlink("", "https://example.com")
        == "\x1b]8;;https://example.com\x1b\\\x1b]8;;\x1b\\"
    )
    assert "file:///home/user/README.md" in hyperlink(
        "README.md", "file:///home/user/README.md"
    )


def test_image_fallback_without_dimensions():
    assert image_fallback("image/png") == "[Image: [image/png]]"


def test_image_fallback_with_dimensions():
    assert (
        image_fallback("image/jpeg", ImageDimensions(10, 20))
        == "[Image: [image/jpeg] 10x20]"
    )


def test_image_fallback_with_filename():
    assert image_fallback("image/png", ImageDimensions(100, 50), "photo.png") == (
        "[Image: photo.png [image/png] 100x50]"
    )


def test_cell_dimensions_default_and_override():
    assert get_cell_dimensions() == CellDimensions(width_px=9, height_px=18)

    set_cell_dimensions(CellDimensions(width_px=12, height_px=24))
    assert get_cell_dimensions() == CellDimensions(width_px=12, height_px=24)


def test_calculate_image_cell_size_uses_default_cell_dimensions():
    assert calculate_image_cell_size(ImageDimensions(800, 600), 80) == ImageCellSize(
        columns=80, rows=30
    )


def test_calculate_image_cell_size_honours_max_height():
    size = calculate_image_cell_size(
        ImageDimensions(10, 100), 10, 5, CellDimensions(10, 10)
    )
    assert size == ImageCellSize(columns=1, rows=5)


def test_calculate_image_cell_size_clamps_to_at_least_one_cell():
    assert calculate_image_cell_size(
        ImageDimensions(100, 100), 0, 0, CellDimensions(10, 10)
    ) == ImageCellSize(columns=1, rows=1)


def test_calculate_image_rows():
    assert calculate_image_rows(ImageDimensions(800, 600), 80) == 30
    assert calculate_image_rows(ImageDimensions(20, 20), 2, CellDimensions(10, 10)) == 2


def test_render_image_returns_none_without_image_support():
    _set_images(None)
    assert render_image("AAAA", ImageDimensions(20, 20)) is None


def test_render_image_kitty_placement_params():
    _set_images("kitty")
    set_cell_dimensions(CellDimensions(10, 10))

    result = render_image(
        "AAAA", ImageDimensions(20, 20), ImageRenderOptions(max_width_cells=2)
    )

    assert result is not None
    assert result.rows == 2
    assert ",c=2,r=2;" in result.sequence
    assert ",C=1," not in result.sequence
    assert result.image_id is None


def test_render_image_kitty_reuses_given_image_id():
    _set_images("kitty")
    set_cell_dimensions(CellDimensions(10, 10))

    result = render_image(
        "AAAA",
        ImageDimensions(20, 20),
        ImageRenderOptions(max_width_cells=2, image_id=7),
    )

    assert result is not None
    assert ",i=7;" in result.sequence
    assert result.image_id == 7


def test_render_image_kitty_can_disable_cursor_movement():
    _set_images("kitty")
    set_cell_dimensions(CellDimensions(10, 10))

    result = render_image(
        "AAAA",
        ImageDimensions(20, 20),
        ImageRenderOptions(max_width_cells=2, move_cursor=False),
    )

    assert result is not None
    assert ",C=1," in result.sequence
    assert result.rows == 2


def test_render_image_kitty_honours_max_height_cells():
    _set_images("kitty")
    set_cell_dimensions(CellDimensions(10, 10))

    result = render_image(
        "AAAA",
        ImageDimensions(10, 100),
        ImageRenderOptions(max_width_cells=10, max_height_cells=5),
    )

    assert result is not None
    assert result.rows == 5
    assert ",c=1,r=5" in result.sequence


def test_render_image_kitty_uses_default_max_width():
    _set_images("kitty")

    result = render_image("AAAA", ImageDimensions(800, 600))

    assert result is not None
    assert result.rows == 30
    assert ",c=80,r=30" in result.sequence


def test_render_image_iterm2_uses_auto_height():
    _set_images("iterm2")
    set_cell_dimensions(CellDimensions(10, 10))

    result = render_image(
        "AAAA", ImageDimensions(20, 20), ImageRenderOptions(max_width_cells=2)
    )

    assert result is not None
    assert result.rows == 2
    assert result.sequence == "\x1b]1337;File=inline=1;width=2;height=auto:AAAA\x07"


def test_render_image_iterm2_can_disable_aspect_ratio_preservation():
    _set_images("iterm2")
    set_cell_dimensions(CellDimensions(10, 10))

    result = render_image(
        "AAAA",
        ImageDimensions(20, 20),
        ImageRenderOptions(max_width_cells=2, preserve_aspect_ratio=False),
    )

    assert result is not None
    assert "preserveAspectRatio=0" in result.sequence

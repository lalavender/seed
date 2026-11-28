"""Tests for OSC 11 / color scheme parsing."""

import pytest

from ui.tui.terminal_colors import (
    RgbColor,
    is_osc11_background_color_response,
    parse_osc11_background_color,
    parse_terminal_color_scheme_report,
)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ("\x1b]11;rgb:0000/8000/ffff\x07", RgbColor(0, 128, 255)),
        ("\x1b]11;rgb:0000/8000/ffff\x1b\\", RgbColor(0, 128, 255)),
        ("\x1b]11;rgb:ffff/0000/0000\x07", RgbColor(255, 0, 0)),
        ("\x1b]11;rgb:1/2/3\x07", RgbColor(17, 34, 51)),
        ("\x1b]11;rgb:8000/8000/8000\x07", RgbColor(128, 128, 128)),
    ],
)
def test_parses_16_bit_osc11_rgb_responses(data, expected):
    assert parse_osc11_background_color(data) == expected


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ("\x1b]11;#ffffff\x1b\\", RgbColor(255, 255, 255)),
        ("\x1b]11;#000000\x07", RgbColor(0, 0, 0)),
        ("\x1b]11;#FFFFFF\x07", RgbColor(255, 255, 255)),
        ("\x1b]11;#00008000ffff\x07", RgbColor(0, 128, 255)),
        ("\x1b]11;#ffffffffffff\x07", RgbColor(255, 255, 255)),
    ],
)
def test_parses_osc11_hex_responses(data, expected):
    assert parse_osc11_background_color(data) == expected


@pytest.mark.parametrize(
    "data",
    [
        "x\x1b]11;#ffffff\x07",
        "\x1b]10;#ffffff\x07",
        "\x1b]11;#ffffff\x07x",
        "\x1b]11;#ffffff",
        "\x1b]11;#fff\x07",
        "\x1b]11;#gggggg\x07",
        "\x1b]11;rgb:0000/8000\x07",
        "\x1b]11;rgb:0000/8000/zzzz\x07",
        "\x1b]11;not-a-color\x07",
        "",
    ],
)
def test_rejects_invalid_osc11_responses(data):
    assert parse_osc11_background_color(data) is None


def test_trims_surrounding_whitespace():
    assert parse_osc11_background_color("\x1b]11; #ffffff \x07") == RgbColor(
        255, 255, 255
    )


def test_accepts_rgba_prefix_and_extra_channels_like_upstream():
    assert parse_osc11_background_color("\x1b]11;rgba:0000/8000/ffff\x07") == RgbColor(
        0, 128, 255
    )
    assert parse_osc11_background_color("\x1b]11;Rgb:0000/8000/ffff\x07") == RgbColor(
        0, 128, 255
    )
    assert parse_osc11_background_color(
        "\x1b]11;rgb:0000/8000/ffff/0000\x07"
    ) == RgbColor(0, 128, 255)


def test_is_osc11_background_color_response():
    assert is_osc11_background_color_response("\x1b]11;#ffffff\x07") is True
    assert (
        is_osc11_background_color_response("\x1b]11;rgb:0000/8000/ffff\x1b\\") is True
    )
    assert is_osc11_background_color_response("\x1b]11;\x07") is True
    assert is_osc11_background_color_response("x\x1b]11;#ffffff\x07") is False
    assert is_osc11_background_color_response("\x1b]11;#ffffff\x07x") is False
    assert is_osc11_background_color_response("\x1b]11;#ffffff") is False
    assert is_osc11_background_color_response("\x1b]10;#ffffff\x07") is False


def test_parses_color_scheme_reports():
    assert parse_terminal_color_scheme_report("\x1b[?997;1n") == "dark"
    assert parse_terminal_color_scheme_report("\x1b[?997;2n") == "light"


@pytest.mark.parametrize(
    "data", ["\x1b[?997;3n", "\x1b[?996n", "x\x1b[?997;1n", "\x1b[?997;1nx", ""]
)
def test_rejects_invalid_color_scheme_reports(data):
    assert parse_terminal_color_scheme_report(data) is None

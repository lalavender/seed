"""Tests for iTerm2 inline image encoding."""

import base64

from ui.tui.images import encode_iterm2, is_image_line


def test_encode_iterm2_defaults_to_inline():
    assert encode_iterm2("AAAA") == "\x1b]1337;File=inline=1:AAAA\x07"


def test_encode_iterm2_can_be_non_inline():
    assert encode_iterm2("AAAA", inline=False) == "\x1b]1337;File=inline=0:AAAA\x07"


def test_encode_iterm2_width_and_height():
    assert encode_iterm2("AAAA", width=2, height="auto") == (
        "\x1b]1337;File=inline=1;width=2;height=auto:AAAA\x07"
    )


def test_encode_iterm2_encodes_name_as_base64():
    sequence = encode_iterm2("AAAA", name="picture.png")
    expected = base64.b64encode(b"picture.png").decode()
    assert f";name={expected}:" in sequence


def test_encode_iterm2_disables_aspect_ratio_preservation_only_when_false():
    assert "preserveAspectRatio" not in encode_iterm2("AAAA")
    assert "preserveAspectRatio" not in encode_iterm2(
        "AAAA", preserve_aspect_ratio=True
    )
    assert encode_iterm2("AAAA", preserve_aspect_ratio=False) == (
        "\x1b]1337;File=inline=1;preserveAspectRatio=0:AAAA\x07"
    )


def test_encoded_iterm2_sequence_is_detected_as_image_line():
    sequence = encode_iterm2("AAAA", width=2)
    assert is_image_line(sequence)
    assert is_image_line("text " + sequence + " more text")

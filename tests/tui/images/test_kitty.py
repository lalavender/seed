"""Tests for Kitty graphics protocol encoding."""

import re

from ui.tui.images import (
    allocate_image_id,
    delete_all_kitty_images,
    delete_kitty_image,
    encode_kitty,
    is_image_line,
)

_CHUNK_PATTERN = re.compile(r"\x1b_G([^;]*);([^\x1b]*)\x1b\\")


def _chunks(sequence: str) -> list[tuple[str, str]]:
    return _CHUNK_PATTERN.findall(sequence)


def test_encode_kitty_single_chunk():
    assert encode_kitty("AAAA") == "\x1b_Ga=T,f=100,q=2;AAAA\x1b\\"


def test_encode_kitty_includes_placement_params():
    assert encode_kitty("AAAA", columns=2, rows=3, image_id=42) == (
        "\x1b_Ga=T,f=100,q=2,c=2,r=3,i=42;AAAA\x1b\\"
    )


def test_encode_kitty_can_request_no_cursor_movement():
    sequence = encode_kitty("AAAA", columns=2, rows=2, move_cursor=False)
    assert sequence.startswith("\x1b_Ga=T,f=100,q=2,C=1,c=2,r=2;")
    assert sequence.endswith(";AAAA\x1b\\")


def test_encode_kitty_keeps_default_cursor_movement():
    assert ",C=1" not in encode_kitty("AAAA", columns=2, rows=2)


def test_encode_kitty_omits_falsy_params():
    assert (
        encode_kitty("AAAA", columns=0, rows=0, image_id=0)
        == "\x1b_Ga=T,f=100,q=2;AAAA\x1b\\"
    )


def test_encode_kitty_does_not_chunk_exactly_at_chunk_size():
    payload = "A" * 4096
    sequence = encode_kitty(payload)
    chunks = _chunks(sequence)
    assert len(chunks) == 1
    assert chunks[0][0] == "a=T,f=100,q=2"
    assert chunks[0][1] == payload


def test_encode_kitty_chunks_long_payload_with_continuations():
    payload = "A" * 4096 + "B" * 4096 + "C" * 10
    chunks = _chunks(encode_kitty(payload))

    assert [params for params, _ in chunks] == ["a=T,f=100,q=2,m=1", "m=1", "m=0"]
    assert [data for _, data in chunks] == ["A" * 4096, "B" * 4096, "C" * 10]
    assert "".join(data for _, data in chunks) == payload


def test_encoded_kitty_sequence_is_detected_as_image_line():
    sequence = encode_kitty("A" * 5000)
    assert is_image_line(sequence)
    assert is_image_line("  " + sequence + "  ")


def test_delete_kitty_image_sequence():
    assert delete_kitty_image(42) == "\x1b_Ga=d,d=I,i=42,q=2\x1b\\"


def test_delete_all_kitty_images_sequence():
    assert delete_all_kitty_images() == "\x1b_Ga=d,d=A,q=2\x1b\\"


def test_allocate_image_id_is_in_kitty_range():
    ids = [allocate_image_id() for _ in range(200)]
    assert all(1 <= image_id <= 0xFFFFFFFE for image_id in ids)

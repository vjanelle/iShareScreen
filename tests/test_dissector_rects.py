import struct

import pytest

from tools.dissector.libs.rect_decoders import (
    framebuffer_update_expected_len, parse_framebuffer_rects,
)


@pytest.mark.parametrize("encoding, payload", [
    (0, b"abcd"), (6, struct.pack(">I", 3) + b"abc"),
    (0x450, struct.pack(">H", 3) + b"abc"), (0x44C, b""),
])
def test_framebuffer_length_and_parse_agree(encoding, payload):
    header = struct.pack(">HHHHHHI", 0, 1, 0, 0, 1, 1, encoding)
    frame = header + payload
    assert framebuffer_update_expected_len(frame + b"next") == len(frame)
    assert parse_framebuffer_rects(frame + b"next")[0].payload == payload
    if payload:
        assert framebuffer_update_expected_len(frame[:-1]) == len(frame)
        assert parse_framebuffer_rects(frame[:-1])[0].payload == payload[:-1]

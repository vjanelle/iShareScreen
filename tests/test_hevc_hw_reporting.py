"""Hardware downloads must not be mistaken for software fallback."""
from types import SimpleNamespace

import pytest

from isharescreen.proxy.media.hevc import HevcDecoder


@pytest.mark.parametrize("context_format,expected", [
    ("cuda", "cuda"),
    ("yuv444p", None),
])
def test_reports_native_codec_format_after_frame_download(context_format, expected):
    decoder = HevcDecoder(num_tiles=1)
    decoder._hw_name = "cuda"
    decoder._hw_no_fallback = False
    decoder._codec = SimpleNamespace(format=SimpleNamespace(name=context_format))
    frame = SimpleNamespace(format=SimpleNamespace(name="yuv444p"), pts=42)

    decoder._publish_frame(frame)

    assert decoder.hw_accel == expected

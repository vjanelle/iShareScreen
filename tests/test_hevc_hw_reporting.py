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


def test_output_changes_logged_per_tile(caplog):
    import av

    decoder = HevcDecoder(num_tiles=2)
    caplog.set_level("INFO")
    for pts, (tile, width) in enumerate([(0, 160), (1, 144), (0, 160), (0, 144)]):
        frame = av.VideoFrame(width, 160, "p010le")
        frame.pts = pts
        decoder._pts_to_tile[pts] = tile
        decoder._publish_frame(frame)

    assert [m for m in caplog.messages if "HEVC tile" in m] == [
        "HEVC tile 0 output: 160x160 p010le (pts=0)",
        "HEVC tile 1 output: 144x160 p010le (pts=1)",
        "HEVC tile 0 output: 144x160 p010le (pts=3)",
    ]

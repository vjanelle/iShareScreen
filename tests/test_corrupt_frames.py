"""Damaged decoder output must never replace the most recent clean picture."""
from types import SimpleNamespace

import av
import pytest

from isharescreen.proxy.media.avc import AvcDecoder
from isharescreen.proxy.media.hevc import HevcDecoder
from isharescreen.proxy.media.qsvhevc import QsvHevcDecoder


@pytest.mark.parametrize("decoder_type", [HevcDecoder, QsvHevcDecoder, AvcDecoder])
@pytest.mark.parametrize("flags", [{"is_corrupt": True}, {"decode_error_flags": 4}, {"flags": 1}])
def test_corrupt_frame_preserves_pending_clean_picture(decoder_type, flags):
    published = []
    decoder = decoder_type(1, on_frame_published=published.append)
    if isinstance(decoder, AvcDecoder):
        decoder._await_key = False
        decoder._dpb_ready = True
    else:
        decoder._dpb_has_idr = True

    def submit(pts, frame):
        if isinstance(decoder, AvcDecoder):
            def decode(packet):
                frame.pts = packet.pts
                return [frame]
            decoder._codec = SimpleNamespace(decode=decode)
            decoder.feed_nalu(bytes([0x61, 0xc0]), 0)
        else:
            frame.pts = pts
            decoder._pts_to_tile[pts] = 0
            decoder._publish_frame(frame)

    submit(1, av.VideoFrame(16, 16, "yuv444p"))
    submit(2, SimpleNamespace(**flags))
    assert published == [0]
    assert decoder.bad_tiles == {0}
    assert decoder.get_frame(0).width == 16
    assert decoder.get_frame(0) is None
    submit(3, av.VideoFrame(32, 16, "yuv444p"))
    assert decoder.get_frame(0).width == 32
    assert published == [0, 0]


def test_libav_missing_reference_skips_only_the_affected_picture():
    from isharescreen.proxy.session import Session, SessionConfig

    session = Session(SessionConfig(host="test", username="test", password=""))
    session._video_codec = "hevc"
    session._observed_tile_count = 1
    published = []
    decoder = HevcDecoder(1, on_frame_published=published.append)
    session._decoder = decoder
    decoder._dpb_has_idr = True
    delayed = []

    def decode(packet):
        frame = av.VideoFrame(16, 16, "yuv444p")
        frame.pts = packet.pts
        if packet.pts == 1:
            session._on_libav_concealment("Could not find ref with POC 8")
        delayed.append(frame)
        return [delayed.pop(0)] if len(delayed) > 1 else []

    decoder._codec = SimpleNamespace(decode=decode)
    for _ in range(4):
        decoder._decode_one(bytes([2, 1, 0x80]), 0)
    # The callback runs during packet 1 while libav is returning picture 0.
    assert published == [0, 0]
    assert decoder._tiles[0].raw_frame.pts == 2
    assert decoder._pts_to_tile == {3: 0}

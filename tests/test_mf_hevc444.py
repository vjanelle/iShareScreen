"""Windows HEVC Video Extensions integration and portable selection tests."""
import re
import threading
from fractions import Fraction

import av
import numpy as np
import pytest

from isharescreen.proxy.media import hwcaps, mfdecode, registry


@pytest.mark.parametrize("supported", [True, False])
def test_windows_auto_never_probes_cuda(monkeypatch, supported):
    monkeypatch.setattr(hwcaps.sys, "platform", "win32")
    monkeypatch.delenv("ISS_HEVC444", raising=False)
    monkeypatch.delenv("ISS_HEVC_CHROMA", raising=False)
    monkeypatch.setattr(hwcaps, "_method_cache", {})
    monkeypatch.setattr(hwcaps, "_mf_hevc444", lambda: supported)
    probes = []
    monkeypatch.setattr(hwcaps, "_probe_one", lambda name: probes.append(name) or True)
    assert registry.normalize_override("mf", "hevc") == "mf-hevc444"
    assert registry.resolve_video_format("auto") == ("hevc", "444")
    assert registry.select("hevc").name == ("mf-hevc444" if supported else "libav-hevc444")
    assert probes == ([] if supported else ["d3d11va"])
    assert "cuda" not in hwcaps.hevc_hwaccels()


@pytest.mark.parametrize("ten_bit", [False, True])
def test_unpack_padded_texture(ten_bit):
    y, u, v = (723, 111, 999) if ten_bit else (77, 23, 199)
    packed = u | y << 10 | v << 20 if ten_bit else v | u << 8 | y << 16
    pixels = np.full((2, 8), packed, dtype="<u4")
    tile = mfdecode._unpack_texture(pixels[:, :5], ten_bit, {})
    pixels.fill(0)
    assert (tile.width, tile.height, tile.bit_depth) == (5, 2, 10 if ten_bit else 8)
    for plane, value in zip((tile.y, tile.u, tile.v), (y, u, v)):
        assert np.frombuffer(plane, "<u2" if ten_bit else "u1").tolist() == [value] * 10


def test_backlog_only_skips_redundant_readback_for_same_tile():
    dec = object.__new__(mfdecode.MFHevcDecoder)
    dec._tiles = [mfdecode._MFSlot(count=1, queued=5), mfdecode._MFSlot(count=1, queued=1)]
    dec._pending = {
        1: (0, 41, 0, True),
        2: (1, 42, 0, False),
        3: (0, 43, 0, False),
        4: (0, 44, 0, False),
    }
    assert not dec._skip_readback(1)  # keyframe
    assert not dec._skip_readback(2)  # final update for tile 1
    assert dec._skip_readback(3)
    assert 3 not in dec._pending
    assert not dec._skip_readback(4)  # limit consecutive skips


def test_corrupt_output_keeps_last_good_picture_and_ack(monkeypatch):
    from unittest.mock import Mock
    from isharescreen.proxy.media.quality_gate import FrameQualityGate

    dec = object.__new__(mfdecode.MFHevcDecoder)
    dec._ctx = Mock()
    dec._ctx.pull_output.side_effect = [(0, 123), (-1, None)]
    dec._ctx.sample_pts.return_value = 2
    dec._gate = FrameQualityGate(1)
    previous = object()
    dec._tiles = [mfdecode._MFSlot(frame=previous, count=1)]
    dec.last_clean_donl = [41]
    dec._pending = {2: (0, 42, 0, False)}
    monkeypatch.setattr(mfdecode, "_HR_STREAM_CHANGE", -2, raising=False)
    monkeypatch.setattr(mfdecode, "_HR_NEED_MORE_INPUT", -1, raising=False)
    monkeypatch.setattr(mfdecode, "_FRAME_CORRUPTION", object(), raising=False)
    monkeypatch.setattr(mfdecode, "_get_attr_uint32", lambda sample, attr: 1, raising=False)
    release = Mock()
    monkeypatch.setattr(mfdecode, "_release", release, raising=False)
    dec._publish()
    release.assert_called_once_with(123)
    dec._ctx.read_tile.assert_not_called()
    assert dec.get_frame(0) is previous
    assert dec.last_clean_donl == [41]
    assert dec.good_counts == [1]
    assert dec.consume_fir_request() == {0}


def _hdr_sample():
    encoder = av.CodecContext.create("libx265", "w")
    encoder.width = encoder.height = 180  # coded at 184 with a display aperture
    encoder.pix_fmt = "yuv444p10le"
    encoder.time_base = Fraction(1, 60)
    encoder.options = {"x265-params": (
        "log-level=error:pools=1:frame-threads=1:bframes=0:lossless=1:"
        "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:range=limited"
    )}
    source = av.VideoFrame(180, 180, encoder.pix_fmt)
    for plane, value in zip(source.planes, (723, 411, 600)):
        plane.update(np.full(plane.buffer_size // 2, value, dtype="<u2").tobytes())
    return bytes((encoder.encode(source) + encoder.encode(None))[0])


@pytest.mark.parametrize("hdr", [False, True])
def test_real_extension_first_frame_and_restart(hdr):
    if not mfdecode.available():
        pytest.skip("Requires HEVC Video Extensions with D3D11 4:4:4")
    sample = _hdr_sample() if hdr else hwcaps._HEVC444_SAMPLE
    nalus = [n for n in re.split(rb"\x00\x00\x00?\x01", sample) if n]
    ready = threading.Event()
    decoder = mfdecode.MFHevcDecoder(2, on_frame_published=lambda ti: ready.set())
    try:
        decoder.set_params(*nalus[:2], {0: nalus[2]})
        decoder.start()
        for i in range(2):
            if i:
                decoder.restart()
            ready.clear()
            decoder.feed_nalu(nalus[-1], i, donl=123 + i)
            assert ready.wait(3), "first frame must arrive without a second input or drain"
            assert decoder.last_clean_donl[i] == 123 + i
            tile = decoder.get_frame(i)
            assert decoder.get_frame(i) is None
            assert tile.is_yuv444
            assert tile.width == tile.height == (180 if hdr else 160)
            if hdr:
                assert tile.bit_depth == 10
                assert (tile.color_range, tile.color_primaries, tile.color_trc) == (1, 9, 16)
                for plane, value in zip((tile.y, tile.u, tile.v), (723, 411, 600)):
                    assert np.all(np.frombuffer(plane, "<u2") == value)
    finally:
        decoder.close()

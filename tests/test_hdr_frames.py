import av
import numpy as np
import pytest
import os
from fractions import Fraction

from isharescreen.proxy.media.decode_common import _av_frame_to_tile


@pytest.mark.parametrize("fmt,depth", [("yuv444p", 8), ("yuv444p10le", 10),
                                      ("yuv420p10le", 10), ("p010le", 10)])
def test_frame_precision_and_hdr_metadata_survive_extraction(fmt, depth):
    frame = av.VideoFrame(18, 16, fmt)
    frame.color_range = 1
    frame.colorspace = 9
    frame.color_primaries = 9
    frame.color_trc = 16
    tile, error = _av_frame_to_tile(frame, [None], set())
    assert tile is not None
    assert tile.bit_depth == depth
    assert (tile.color_range, tile.colorspace, tile.color_primaries, tile.color_trc) == (1, 9, 9, 16)
    assert not error


def test_ten_bit_samples_are_not_quantized_to_eight_bits():
    frame = av.VideoFrame(18, 16, "yuv444p10le")
    for plane in frame.planes:
        data = np.zeros((plane.height, plane.line_size // 2), dtype="<u2")
        data[:, :18] = np.arange(18, dtype=np.uint16) + 512
        plane.update(data.tobytes())
    tile, _ = _av_frame_to_tile(frame, [None], set())
    assert tile is not None
    actual = np.frombuffer(tile.y, dtype="<u2").reshape(16, tile.y_stride // 2)
    np.testing.assert_array_equal(actual[0, :18], np.arange(18) + 512)


def test_extraction_can_preserve_nvdec_sample_alignment():
    frame = av.VideoFrame(18, 16, "yuv444p10msble")
    for plane in frame.planes:
        data = np.full((plane.height, plane.line_size // 2), 723 << 6, dtype="<u2")
        plane.update(data.tobytes())

    aligned, _ = _av_frame_to_tile(frame, [None], set(), preserve_msb=True)
    canonical, _ = _av_frame_to_tile(frame, [None], set())
    del frame
    assert aligned.samples_msb_aligned and not canonical.samples_msb_aligned
    assert isinstance(aligned.y, memoryview) and aligned.y.readonly
    assert np.frombuffer(aligned.y, dtype="<u2")[0] == 723 << 6
    assert np.frombuffer(canonical.y, dtype="<u2")[0] == 723


@pytest.mark.skipif(os.environ.get("ISS_TEST_GPU") != "1", reason="requires actual CUDA decoding")
def test_nvdec_preserves_pq_metadata_and_high_precision_samples():
    from av.codec.hwaccel import HWAccel

    encoder = av.CodecContext.create("libx265", "w")
    encoder.width = encoder.height = 160
    encoder.pix_fmt = "yuv444p10le"
    encoder.time_base = Fraction(1, 60)
    encoder.options = {"x265-params": "log-level=error:pools=1:frame-threads=1:lossless=1:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:range=limited"}
    source = av.VideoFrame(160, 160, "yuv444p10le")
    for index, plane in enumerate(source.planes):
        samples = np.full((plane.height, plane.line_size // 2), 723 if index == 0 else 512, dtype="<u2")
        plane.update(samples.tobytes())
    packets = encoder.encode(source) + encoder.encode(None)
    decoder = av.CodecContext.create("hevc", "r", hwaccel=HWAccel(device_type="cuda", allow_software_fallback=False))
    frames = []
    for packet in packets:
        frames += decoder.decode(av.Packet(bytes(packet)))
    frames += decoder.decode(None)
    assert decoder.is_hwaccel and decoder.format.name == "cuda"
    tile, _ = _av_frame_to_tile(frames[0], [None], set())
    assert tile.bit_depth >= 10
    assert (tile.color_range, tile.color_primaries, tile.color_trc) == (1, 9, 16)
    pixels = np.frombuffer(tile.y, dtype="<u2")
    assert abs(float(pixels[0]) / ((1 << tile.bit_depth) - 1) - 723 / 1023) < 0.001

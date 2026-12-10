"""Real GPU tests opt in with ISS_TEST_GPU=1; no remote Mac is needed."""
import os

import numpy as np
import pytest

from isharescreen.proxy.media.tiles import TileFrame
from isharescreen.frontend.desktop.color import HDR_UNORM_FEATURE, normalized_plane


def test_normalization_preserves_stride_and_ten_bit_steps():
    data = np.array([[512, 513, 999], [514, 515, 999]], dtype="<u2")
    result = normalized_plane(data.tobytes(), 6, 2, 2, 10)
    np.testing.assert_allclose(result.astype(np.float32),
                               np.array([[512, 513], [514, 515]]) / 1023, atol=0.00025)


@pytest.fixture(scope="module", params=[False, True], ids=["fp16", "unorm16"])
def device(request):
    if os.environ.get("ISS_TEST_GPU") != "1":
        pytest.skip("set ISS_TEST_GPU=1 for actual GPU HDR verification")
    import wgpu
    adapter = wgpu.gpu.request_adapter_sync(power_preference="high-performance")
    features = []
    if request.param:
        if HDR_UNORM_FEATURE not in adapter.features:
            pytest.skip("adapter lacks filterable 16-bit normalized textures")
        features.append(HDR_UNORM_FEATURE)
    return adapter.request_device_sync(required_features=features)


def _render(device, ycode, *, depth=10, trc=16, primaries=9, limited=True, white_nits=80,
            ucode=None, vcode=None, matrix=9, cursor=False, msb_aligned=False):
    import wgpu
    from isharescreen.frontend.desktop.gpu import Renderer

    side = 16
    dtype = np.uint8 if depth == 8 else np.dtype("<u2")
    stride = side + 4 if msb_aligned else side
    shift = 16 - depth if msb_aligned else 0
    neutral = 1 << (depth - 1)
    y, u, v = (np.full((side, stride), code << shift, dtype=dtype).tobytes() for code in (
        ycode, neutral if ucode is None else ucode, neutral if vcode is None else vcode,
    ))
    if msb_aligned:
        y, u, v = memoryview(y), memoryview(u), memoryview(v)
    stride_bytes = stride * np.dtype(dtype).itemsize
    tile = TileFrame(y, u, v, side, side, stride_bytes, stride_bytes, side, side,
                     bit_depth=depth, color_range=1 if limited else 2,
                     colorspace=matrix, color_primaries=primaries, color_trc=trc,
                     samples_msb_aligned=msb_aligned)
    renderer = Renderer(device, "rgba16float", side, side, hdr=True)
    assert renderer._y_tex.format == (
        "r16unorm" if HDR_UNORM_FEATURE in device.features else "r16float"
    )
    renderer.upload_tile(0, tile, side)
    renderer.set_hdr_white_nits(white_nits)
    if cursor:
        from types import SimpleNamespace
        renderer.set_cursor_image(SimpleNamespace(width=2, height=2, hotspot_x=0, hotspot_y=0,
                                                  rgba=bytes([255, 255, 255, 255]) * 4))
        renderer.set_cursor_pos((8, 8))
    target = device.create_texture(size=(side, side, 1), format="rgba16float",
                                   usage=wgpu.TextureUsage.RENDER_ATTACHMENT | wgpu.TextureUsage.COPY_SRC)
    renderer.draw(target.create_view(), side, side)
    pixels = device.queue.read_texture({"texture": target},
                                      {"bytes_per_row": side * 8}, (side, side, 1))
    return np.frombuffer(pixels, dtype=np.float16).reshape(side, side, 4)[8, 8].astype(float)


def test_pq_highlight_remains_above_sdr_white_on_gpu(device):
    code = 723  # limited-range 10-bit PQ, approximately 1000 nits
    signal = (code - 64) / 876
    p = signal ** (1 / 78.84375)
    expected = (max(p - 0.8359375, 0) / (18.8515625 - 18.6875 * p)) ** (1 / 0.1593017578125) * 125
    pixel = _render(device, code)
    np.testing.assert_allclose(pixel[:3], expected, rtol=0.015)
    assert np.all(pixel[:3] > 10)


def test_limited_range_black_is_black_on_gpu(device):
    np.testing.assert_allclose(_render(device, 64)[:3], 0, atol=0.00001)


def test_left_aligned_padded_planes_render_like_right_aligned_planes(device):
    expected = _render(device, 670, ucode=515, vcode=610)
    actual = _render(device, 670, ucode=515, vcode=610, msb_aligned=True)
    np.testing.assert_array_equal(actual, expected)


def test_hlg_reference_peak_is_1000_nits_on_gpu(device):
    np.testing.assert_allclose(_render(device, 940, trc=18)[:3], 12.5, rtol=0.005)


def test_eight_bit_sdr_is_linearized_in_hdr_surface(device):
    np.testing.assert_allclose(_render(device, 235, depth=8, trc=1, primaries=1)[:3], 1, atol=0.002)


def test_hdr_desktop_white_matches_windows_white_level(device):
    # 240-nit Windows desktop white is scRGB 3.0; avoid dim 80-nit SDR UI.
    pixel = _render(device, 235, depth=8, trc=1, primaries=1, white_nits=240)
    np.testing.assert_allclose(pixel[:3], 3, atol=0.005)


def test_brightness_adjustment_preserves_highlights_above_paper_white(device):
    reference = _render(device, 723)
    brighter = _render(device, 723, white_nits=240)
    np.testing.assert_allclose(brighter[:3], reference[:3] * 3, rtol=0.005)
    assert np.all(brighter[:3] > 3)


def test_cursor_white_matches_the_hdr_desktop_white(device):
    pixel = _render(device, 64, white_nits=240, cursor=True)
    np.testing.assert_allclose(pixel[:3], 3, atol=0.005)


@pytest.mark.parametrize("primaries,matrix,xy,kr,kb", [
    (9, 9, [(0.708, 0.292), (0.170, 0.797), (0.131, 0.046)], 0.2627, 0.0593),
    (12, 1, [(0.680, 0.320), (0.265, 0.690), (0.150, 0.060)], 0.2126, 0.0722),
])
def test_saturated_hdr_color_uses_the_source_gamut(device, primaries, matrix, xy, kr, kb):
    # Independent chromaticity-based reference, rather than copying shader coefficients.
    def rgb_to_xyz(primaries_xy):
        basis = np.array([[x / y for x, y in primaries_xy], [1, 1, 1],
                          [(1 - x - y) / y for x, y in primaries_xy]])
        white = np.array([0.3127 / 0.3290, 1, (1 - 0.3127 - 0.3290) / 0.3290])
        return basis @ np.diag(np.linalg.solve(basis, white))

    r, g, b = 0.7, 0.3, 0.2
    y = kr * r + (1 - kr - kb) * g + kb * b
    codes = np.rint([y * 1023, (b - y) / (2 * (1 - kb)) * 1023 + 512,
                    (r - y) / (2 * (1 - kr)) * 1023 + 512]).astype(int)
    yy, uu, vv = (codes / 1023).astype(np.float16).astype(float)
    cb, cr = uu - 512 / 1023, vv - 512 / 1023
    rgb = np.array([yy + 2 * (1 - kr) * cr,
                    yy - 2 * kb * (1 - kb) / (1 - kr - kb) * cb - 2 * kr * (1 - kr) / (1 - kr - kb) * cr,
                    yy + 2 * (1 - kb) * cb])
    p = rgb ** (1 / 78.84375)
    linear = (np.maximum(p - 0.8359375, 0) / (18.8515625 - 18.6875 * p)) ** (1 / 0.1593017578125) * 125
    rec709 = rgb_to_xyz([(0.64, 0.33), (0.30, 0.60), (0.15, 0.06)])
    expected = np.linalg.solve(rec709, rgb_to_xyz(xy)) @ linear
    pixel = _render(device, int(codes[0]), ucode=int(codes[1]), vcode=int(codes[2]),
                    matrix=matrix, primaries=primaries, limited=False)
    np.testing.assert_allclose(pixel[:3], expected, rtol=0.01, atol=0.005)

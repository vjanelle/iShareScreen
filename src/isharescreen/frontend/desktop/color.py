"""YUV signal interpretation for Windows linear-scRGB HDR presentation.

FFmpeg AVColor* enum values are kept on TileFrame. scRGB uses Rec.709
primaries and linear light, with 1.0 representing 80 cd/m² (Windows DXGI).
ST 2084/PQ represents absolute luminance; HLG uses a 1000-nit reference
display and the BT.2100 luminance-dependent system gamma of 1.2.
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np

from ...proxy.media.tiles import TileFrame


HDR_UNORM_FEATURE = "texture-format16bit-norm"


def color_uniform(tile: TileFrame, white_nits: float = 80.0, *, unorm16: bool = False) -> np.ndarray:
    maximum = (1 << tile.bit_depth) - 1
    step = 1 << max(0, tile.bit_depth - 8)
    if tile.color_range == 1:  # AVCOL_RANGE_MPEG: video/limited range
        levels = (16 * step / maximum, maximum / (219 * step),
                  128 * step / maximum, maximum / (224 * step))
    else:
        levels = (0.0, 1.0, (1 << (tile.bit_depth - 1)) / maximum, 1.0)
    kr, kb = {5: (0.299, 0.114), 6: (0.299, 0.114),
              9: (0.2627, 0.0593), 10: (0.2627, 0.0593)}.get(tile.colorspace, (0.2126, 0.0722))
    # UNORM textures divide left-aligned sample codes by 65535 on fetch.
    sample_scale = 65535 / (maximum << (16 - tile.bit_depth)) if unorm16 else 1.0
    return np.array((*levels, kr, kb, tile.color_trc, tile.color_primaries,
                     white_nits / 80.0, sample_scale, 0.0, 0.0), dtype=np.float32)


@lru_cache(maxsize=8)
def _normalized_samples(bit_depth: int) -> np.ndarray:
    # Cover the full storage word so out-of-range codes retain the same
    # conversion as valid samples. Keep the table small enough for CPU cache.
    storage_values = 256 if bit_depth <= 8 else 65536
    return (np.arange(storage_values) / ((1 << bit_depth) - 1)).astype(np.float16)


def normalized_plane(data: bytes, stride: int, width: int, height: int,
                     bit_depth: int) -> np.ndarray:
    """Normalize padded 8/16-bit planar samples for filterable r16float upload."""
    dtype = np.uint8 if bit_depth <= 8 else np.dtype("<u2")
    samples = np.frombuffer(data, dtype=dtype).reshape(height, stride // np.dtype(dtype).itemsize)
    # Look up the rounded FP16 values directly to avoid a float64 work array
    # and per-pixel FP16 conversion on every upload.
    return _normalized_samples(bit_depth)[samples[:, :width]]


def unorm16_plane(data: bytes, stride: int, width: int, height: int,
                  bit_depth: int) -> np.ndarray:
    """Left-align the sample codes without rounding them to FP16 values."""
    dtype = np.dtype(np.uint8 if bit_depth <= 8 else "<u2")
    samples = np.frombuffer(data, dtype=dtype).reshape(height, stride // dtype.itemsize)
    return np.left_shift(samples[:, :width], 16 - bit_depth, dtype=np.uint16)


# Shared by planar and biplanar shaders; their binding index is substituted
# at compile time. No clipping after the gamut conversion: negative or >1
# scRGB components preserve colors outside Rec.709 and HDR highlights.
WGSL_COLOR = """
struct ColorSignal {
    levels: vec4<f32>,
    encoding: vec4<f32>,
    display: vec4<f32>,
};
@group(0) @binding(COLOR_BINDING) var<uniform> C: ColorSignal;

fn signal_to_scrgb(yuv: vec3<f32>) -> vec3<f32> {
    let signal = yuv * C.display.y;
    let y = (signal.x - C.levels.x) * C.levels.y;
    let cb = (signal.y - C.levels.z) * C.levels.w;
    let cr = (signal.z - C.levels.z) * C.levels.w;
    let kr = C.encoding.x;
    let kb = C.encoding.y;
    let kg = 1.0 - kr - kb;
    var rgb = max(vec3<f32>(
        y + 2.0 * (1.0 - kr) * cr,
        y - 2.0 * kb * (1.0 - kb) / kg * cb - 2.0 * kr * (1.0 - kr) / kg * cr,
        y + 2.0 * (1.0 - kb) * cb), vec3<f32>(0.0));
    let trc = i32(C.encoding.z);
    if trc == 16 {  // SMPTE ST 2084: absolute nits, then scRGB units
        let p = pow(rgb, vec3<f32>(1.0 / 78.84375));
        rgb = pow(max(p - vec3<f32>(0.8359375), vec3<f32>(0.0)) /
                  max(vec3<f32>(18.8515625) - 18.6875 * p, vec3<f32>(0.000001)),
                  vec3<f32>(1.0 / 0.1593017578125)) * 125.0;
    } else if trc == 18 {  // ARIB STD-B67 / BT.2100 HLG
        rgb = select((exp((rgb - vec3<f32>(0.55991073)) / 0.17883277) +
                      vec3<f32>(0.28466892)) / 12.0,
                     rgb * rgb / 3.0, rgb <= vec3<f32>(0.5));
        let luminance = max(dot(rgb, vec3<f32>(kr, kg, kb)), 0.0);
        rgb *= pow(luminance, 0.2) * 12.5;
    } else if trc == 8 {  // already linear
        // SDR reference white is 80 nits, matching scRGB's 1.0.
    } else if trc == 13 {  // IEC 61966-2-1 sRGB
        rgb = select(pow((rgb + vec3<f32>(0.055)) / 1.055, vec3<f32>(2.4)),
                     rgb / 12.92, rgb <= vec3<f32>(0.04045));
    } else {  // BT.709 / unspecified SDR
        rgb = select(pow((rgb + vec3<f32>(0.099)) / 1.099, vec3<f32>(1.0 / 0.45)),
                     rgb / 4.5, rgb < vec3<f32>(0.081));
    }
    let primaries = i32(C.encoding.w);
    if primaries == 9 {  // BT.2020 -> linear Rec.709
        rgb = vec3<f32>(dot(rgb, vec3<f32>(1.660491, -0.587641, -0.072850)),
                        dot(rgb, vec3<f32>(-0.124550, 1.132900, -0.008349)),
                        dot(rgb, vec3<f32>(-0.018151, -0.100579, 1.118730)));
    } else if primaries == 12 {  // Display P3 / SMPTE 432 -> Rec.709
        rgb = vec3<f32>(dot(rgb, vec3<f32>(1.224940, -0.224940, 0.0)),
                        dot(rgb, vec3<f32>(-0.042057, 1.042057, 0.0)),
                        dot(rgb, vec3<f32>(-0.019638, -0.078636, 1.098274)));
    }
    return rgb * C.display.x;
}
"""

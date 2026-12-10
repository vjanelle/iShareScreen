"""`TileFrame` — the decoder→consumer protocol.

Both the FFmpeg HEVC decoder and downstream consumers agree on this
shape. Frontends should not assume any other internal type from the
media subpackage.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class TileFrame:
    """One decoded video tile in YUV planar form.

    Two on-the-wire chroma layouts are represented:

    * **Planar** (the common case): `u` and `v` are separate U and V
      planes. Source can be 4:2:0 (`chroma_width == width // 2`,
      `chroma_height == height // 2`) or 4:4:4 (`chroma_width == width`,
      `chroma_height == height`). Apple's HEVC RExt is 4:4:4.

    * **NV12 passthrough**: `v is None` and `u` carries the NV12-style
      interleaved UV plane verbatim. Reserved for fast paths where the
      consumer wants to skip the deinterleave; not currently produced by
      the FFmpeg decoder (it always emits planar).
    """
    y: bytes | memoryview
    u: bytes | memoryview
    v: bytes | memoryview | None
    width: int
    height: int
    y_stride: int
    uv_stride: int
    chroma_width: int
    chroma_height: int
    # Planar >8-bit samples are little-endian. By default they are right-aligned.
    # FFmpeg AVColor* enum values survive hardware frame downloads unchanged.
    bit_depth: int = 8
    color_range: int = 2
    colorspace: int = 1
    color_primaries: int = 1
    color_trc: int = 1
    samples_msb_aligned: bool = False

    @property
    def is_nv12_passthrough(self) -> bool:
        return self.v is None

    @property
    def is_yuv444(self) -> bool:
        return self.chroma_width == self.width and self.chroma_height == self.height


class BurstNaluCache(dict[int, list[bytes]]):
    """Per-tile compatibility view plus the actual RTP-timestamp decode order.

    Tiles can have different update rates. Their list indices are therefore
    not frame timestamps and cannot reconstruct cross-tile decode order.
    """

    def __init__(self, tiles, decode_order):
        super().__init__((ti, list(nalus)) for ti, nalus in tiles.items())
        self.decode_order = list(decode_order)

    def copy(self):
        return BurstNaluCache(self, self.decode_order)


def iter_burst_nalus(cache):
    if isinstance(cache, BurstNaluCache):
        yield from cache.decode_order
        return
    # Legacy callers without RTP timestamps can only supply round-robin order.
    for index in range(max((len(v) for v in cache.values()), default=0)):
        for ti in sorted(cache):
            if index < len(cache[ti]):
                yield ti, cache[ti][index]


__all__ = ["TileFrame", "BurstNaluCache", "iter_burst_nalus"]

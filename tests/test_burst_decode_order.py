import struct

import pytest

from isharescreen.proxy.protocol.burst import gather_initial_burst


class _Packets:
    def decrypt(self, packet):
        return packet[:12], packet[12:]

    def get_primary_ssrc_group(self, tier=0):
        return {100, 101}


def _packet(ssrc, timestamp, sequence, nalu, marker=True):
    payload = nalu[:2] + b"\x00\x00" + nalu[2:]
    return struct.pack(">BBHII", 0x80, 100 | (128 if marker else 0), sequence, timestamp, ssrc) + payload


@pytest.mark.parametrize("base", [100, 0xfffffffe])
def test_burst_preserves_timestamps_when_tiles_have_unequal_counts(monkeypatch, base):
    from isharescreen.proxy.media.tiles import iter_burst_nalus
    monkeypatch.setenv("ISS_TILES_PER_FRAME", "4")
    params = [b"\x40\x01\xaa", b"\x42\x01\xbb", b"\x44\x01\x80"]
    ap = b"\x60\x01" + b"".join(struct.pack(">H", len(n)) + n for n in params)
    t = lambda delta: (base + delta) & 0xffffffff
    idr = b"\x28\x01\x80IDR"
    a, b, c, d = [b"\x02\x01\x80" + bytes([x]) for x in range(4)]
    packets = [_packet(100, t(0), 0, ap, marker=False),
               _packet(100, t(1), 1, idr),
               _packet(101, t(3), 1, d),  # Later picture arrived early.
               _packet(100, t(2), 2, a),
               _packet(100, t(3), 3, c),
               _packet(101, t(2), 0, b)]
    monkeypatch.setattr("isharescreen.proxy.protocol.burst.time.sleep",
                        lambda _: pytest.fail("already collected burst must not wait"))
    burst = gather_initial_burst(packets, _Packets())
    expected = [(0, idr), (0, a), (1, b), (0, c), (1, d)]
    assert list(iter_burst_nalus(burst.tile_nalus)) == expected
    # Hardware fallback must retain the same order when replaying its cache.
    assert list(iter_burst_nalus(burst.tile_nalus.copy())) == expected
    assert burst.missing_idr_tiles(2) == []  # HEVC's tile-0 IDR roots the shared DPB.


def test_hevc_decoder_consumes_explicit_burst_order():
    from isharescreen.proxy.media.hevc import HevcDecoder
    from isharescreen.proxy.media.tiles import BurstNaluCache

    decoder = HevcDecoder(2, prefer_hwaccel=False)
    order = [(0, b"\x28\x01\x80"), (0, b"\x02\x01\x80a"), (1, b"\x02\x01\x80b")]
    cache = BurstNaluCache({0: [order[0][1], order[1][1]], 1: [order[2][1]]}, order)
    decoded = []
    decoder._decode_one = lambda nalu, ti: decoded.append((ti, nalu))
    decoder.feed_burst(cache)
    assert decoded == order

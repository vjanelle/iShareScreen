from queue import Queue
from threading import current_thread

import pytest

from isharescreen.proxy.media.hevc import HevcDecoder
from isharescreen.proxy.media.qsvhevc import QsvHevcDecoder


@pytest.mark.parametrize("decoder_type", [HevcDecoder, QsvHevcDecoder])
def test_burst_then_worker_restart(decoder_type):
    decoder = decoder_type(num_tiles=1)
    received = Queue()
    decoder._decode_one = lambda data, tile: received.put((current_thread(), data, tile))
    decoder._sync_decode_mode = True
    decoder._submit_decode(b"burst", 0)
    assert received.get_nowait() == (current_thread(), b"burst", 0)
    assert decoder._worker is None
    decoder._sync_decode_mode = False
    for payload in (b"first", b"after restart"):
        try:
            decoder._submit_decode(payload, 0)
            worker = decoder._worker
            assert received.get(timeout=2) == (worker, payload, 0)
            assert decoder._queue.maxsize == decoder.decode_queue_cap
        finally:
            decoder._stop_worker()
        assert not worker.is_alive()
        assert decoder.decode_queue_depth == 0


@pytest.mark.parametrize("kind", [19, 20])
def test_live_single_picture_idr_starts_a_new_poc_sequence(kind):
    decoder = HevcDecoder(num_tiles=1)
    decoder._submit_decode = lambda *_: None
    tracker = decoder._rps_tracker
    tracker._prev_poc_msb = 256
    tracker._prev_poc_lsb = 170
    tracker._seen_pocs.add(426)
    decoder.feed_nalu(bytes([kind << 1, 1, 0x80]), 0)
    assert tracker._prev_poc_msb == tracker._prev_poc_lsb == 0
    assert tracker._seen_pocs == {0}


@pytest.mark.parametrize("tiles, kind", [(4, 20), (1, 21)])
def test_tile_idr_and_cra_preserve_reference_history(tiles, kind):
    decoder = HevcDecoder(num_tiles=tiles)
    decoder._submit_decode = lambda *_: None
    decoder._rps_tracker._seen_pocs.add(42)
    decoder.feed_nalu(bytes([kind << 1, 1, 0x80]), 0)
    assert 42 in decoder._rps_tracker._seen_pocs

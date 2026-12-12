"""AVC RTP loss waits briefly for NACK repair without reordering frames."""
from __future__ import annotations

import threading
import queue
import time
import types
import pytest

from isharescreen.proxy.media.quality_gate import FrameQualityGate
from isharescreen.proxy.session import Session, SessionConfig


def _group_session(codec="avc") -> Session:
    session = Session(SessionConfig(host="test", username="test", password=""))
    session._video_codec = codec
    return session


def test_burst_handoff_indexes_existing_packets_and_ignores_duplicates():
    session = _group_session("hevc")
    key = (100, 200)
    session._pending_groups[key] = [(65535, False, b"original")]
    session._group_arrival[key] = 10.0
    session._queue_video_group_packet(*key, 65535, False, b"duplicate")
    session._queue_video_group_packet(*key, 0, False, b"next")
    assert session._pending_groups[key] == [(65535, False, b"original"), (0, False, b"next")]
    assert session._group_arrival[key] == 10.0


def test_idle_video_queue_rechecks_pending_repair_before_deadline():
    from isharescreen.proxy.session import _RTP_REPAIR_WAIT_S

    session = _group_session()
    session._video_decryptor = object()
    session._stop_evt = threading.Event()
    session._last_group_marker_seq[100] = 10
    session._queue_video_group_packet(100, 200, 12, True, b"end")

    def receive(timeout):
        assert 0 < timeout <= _RTP_REPAIR_WAIT_S
        session._stop_evt.set()
        raise queue.Empty

    session._video_q = types.SimpleNamespace(get=receive)
    session._video_process_loop()


def test_sequence_sort_handles_65535_to_zero_wrap():
    packets = [
        (0, False, b"zero"),
        (1, True, b"one"),
        (65534, False, b"penultimate"),
        (65535, False, b"last"),
    ]

    ordered = Session._sorted_group_packets(packets)

    assert [p[0] for p in ordered] == [65534, 65535, 0, 1]


@pytest.mark.parametrize("codec", ["avc", "hevc"])
def test_missing_first_packet_of_next_group_waits_for_repair(codec):
    session = _group_session(codec)
    session._last_group_marker_seq[0x1000] = 10
    key = (0x1000, 200)

    session._queue_video_group_packet(*key, 12, True, b"end")

    assert key in session._group_repair_deadline
    assert key in session._pending_groups


@pytest.mark.parametrize("codec", ["avc", "hevc"])
def test_incomplete_marker_waits_and_late_packet_unblocks_in_order(codec):
    session = _group_session(codec)
    flushed: list[tuple[int, int]] = []

    def flush(key):
        flushed.append(key)
        grp = session._pending_groups[key]
        markers = [seq for seq, marker, _payload in grp if marker]
        if markers:
            session._last_group_marker_seq[key[0]] = markers[-1]
        session._pending_groups.pop(key, None)
        session._group_arrival.pop(key, None)
        session._group_repair_deadline.pop(key, None)
        session._recently_flushed[key] = time.monotonic()

    session._flush_group = flush
    first = (0x1000, 100)
    later = (0x1000, 200)

    session._queue_video_group_packet(*first, 10, False, b"a")
    session._queue_video_group_packet(*first, 12, True, b"c")
    session._queue_video_group_packet(*later, 13, True, b"next")

    assert first in session._group_repair_deadline
    assert flushed == []

    # Retransmitted seq=11 completes the blocked AU. It must flush before the
    # already-complete later timestamp.
    session._queue_video_group_packet(*first, 11, False, b"b")

    assert flushed == [first, later]


@pytest.mark.parametrize("codec", ["avc", "hevc"])
def test_missing_marker_blocks_later_group_until_timeout(codec):
    session = _group_session(codec)
    session._last_group_marker_seq[0x1000] = 9
    session._decoder = types.SimpleNamespace(
        _gate=FrameQualityGate(1),
        mark_reference_chain_broken=lambda _trigger: None,
    )
    session._ssrc_to_tile = {0x1000: 0}
    session._tx_wakeup = threading.Event()
    flushed: list[tuple[int, int]] = []

    def flush(key):
        flushed.append(key)
        grp = session._pending_groups.pop(key)
        session._group_arrival.pop(key, None)
        session._group_repair_deadline.pop(key, None)
        markers = [seq for seq, marker, _payload in grp if marker]
        if markers:
            session._last_group_marker_seq[key[0]] = markers[-1]

    session._flush_group = flush
    missing_marker = (0x1000, 100)
    later = (0x1000, 200)
    session._queue_video_group_packet(*missing_marker, 10, False, b"tail")
    session._queue_video_group_packet(*later, 12, True, b"next")

    assert missing_marker in session._group_repair_deadline
    assert flushed == []

    session._group_repair_deadline[missing_marker] = time.monotonic() - 0.001
    session._evict_stale_groups()

    assert flushed == [later]


@pytest.mark.parametrize("codec", ["avc", "hevc"])
def test_wholly_missing_au_retransmission_restores_decode_order(codec):
    session = _group_session(codec)
    session._last_group_marker_seq[0x1000] = 9
    flushed: list[tuple[int, int]] = []

    def flush(key):
        flushed.append(key)
        grp = session._pending_groups.pop(key)
        session._group_arrival.pop(key, None)
        session._group_repair_deadline.pop(key, None)
        markers = [seq for seq, marker, _payload in grp if marker]
        if markers:
            session._last_group_marker_seq[key[0]] = markers[-1]

    session._flush_group = flush
    later = (0x1000, 200)
    retransmitted = (0x1000, 100)

    # AU 100 (seq 10-12) was wholly absent, so AU 200 exposes the gap first.
    session._queue_video_group_packet(*later, 13, True, b"later")
    assert later in session._group_repair_deadline

    # Its NACK retransmission arrives later in wall-clock time but must decode
    # first based on sequence distance from the last consumed marker.
    session._queue_video_group_packet(*retransmitted, 10, False, b"a")
    session._queue_video_group_packet(*retransmitted, 11, False, b"b")
    session._queue_video_group_packet(*retransmitted, 12, True, b"c")

    assert flushed == [retransmitted, later]


@pytest.mark.parametrize("codec", ["avc", "hevc"])
def test_expired_repair_drops_frame_and_arms_reference_recovery(codec):
    session = _group_session(codec)
    gate = FrameQualityGate(1)
    broken: list[str] = []
    session._decoder = types.SimpleNamespace(
        _gate=gate,
        mark_reference_chain_broken=broken.append,
    )
    session._ssrc_to_tile = {0x1000: 0}
    session._tx_wakeup = threading.Event()
    key = (0x1000, 100)

    session._queue_video_group_packet(*key, 10, False, b"a")
    session._queue_video_group_packet(*key, 12, True, b"c")
    session._group_repair_deadline[key] = time.monotonic() - 0.001

    session._evict_stale_groups()

    assert key not in session._pending_groups
    assert gate._keyframe_required == {0}
    assert len(broken) == 1
    assert "NACK/reorder timeout" in broken[0]
    assert session._tx_wakeup.is_set()


def test_sequence_gap_wakes_nack_without_immediate_decoder_failure():
    session = _group_session()
    gate = FrameQualityGate(1)
    session._decoder = types.SimpleNamespace(_gate=gate)
    session._ssrc_to_tile = {0x1000: 0}
    session._max_seq = {0x1000: 10}
    session._roc = {0x1000: 0}
    session._lost_pkts_per_tile = [0]
    session._last_video_pkt_t = 0.0
    session._tx_wakeup = threading.Event()

    session._track_seq(0x1000, 12)

    assert session._nack_pending[0x1000] == {11}
    assert gate._keyframe_required == set()
    assert session._tx_wakeup.is_set()


def test_hevc_repair_holds_other_tiles_that_share_the_reference():
    session = _group_session("hevc")
    session._ssrc_to_tile = {0x1000: 0, 0x1001: 1}
    flushed = []

    def flush(key):
        flushed.append(key)
        packets = session._sorted_group_packets(session._pending_groups.pop(key))
        session._last_group_marker_seq[key[0]] = packets[-1][0]
        session._group_arrival.pop(key, None)
        session._group_repair_deadline.pop(key, None)

    session._flush_group = flush
    reference = (0x1000, 100)
    dependent = (0x1001, 200)
    session._queue_video_group_packet(*reference, 10, False, b"a")
    session._queue_video_group_packet(*reference, 12, True, b"c")
    session._queue_video_group_packet(*dependent, 20, True, b"dependent")
    assert flushed == []
    session._queue_video_group_packet(*reference, 11, False, b"repair")
    assert flushed == [reference, dependent]


def test_markerless_hevc_parameters_are_harvested_before_next_picture():
    import struct
    session = _group_session("hevc")
    session._negotiation = types.SimpleNamespace(canvas_tiles=1)
    session._ssrc_to_tile = {0x1000: 0}
    flushed = []

    def flush(key):
        flushed.append(key)
        packets = session._sorted_group_packets(session._pending_groups.pop(key))
        session._last_group_marker_seq[key[0]] = packets[-1][0]
        session._group_arrival.pop(key, None)
        session._group_repair_deadline.pop(key, None)

    session._flush_group = flush
    parameters, picture = (0x1000, 100), (0x1000, 200)
    sps = b"\x42\x01\x80"
    ap = b"\x60\x01" + struct.pack(">H", len(sps)) + sps
    session._queue_video_group_packet(*parameters, 10, False, ap)
    session._queue_video_group_packet(*picture, 11, True, b"\x28\x01\x80")
    assert flushed == [parameters, picture]
    assert session._group_repair_deadline == {}

@pytest.mark.parametrize("codec", ["avc", "hevc"])
@pytest.mark.parametrize("age", [0.1, 0.25])
def test_overlapping_repair_windows_preserve_complete_successors(monkeypatch, codec, age):
    session = _group_session(codec)
    session._ssrc_to_tile = {100: 0}
    broken = []
    session._decoder = types.SimpleNamespace(
        _gate=FrameQualityGate(1), mark_reference_chain_broken=broken.append,
    )
    flushed = []

    def flush(key):
        flushed.append(key)
        packets = session._pending_groups.pop(key)
        session._last_group_marker_seq[key[0]] = packets[-1][0]
        session._group_arrival.pop(key)

    session._flush_group = flush
    now = 100.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    # Two damaged pictures with a complete picture behind each.
    for ts, seq, marker in [(1, 10, False), (1, 12, True), (2, 13, True),
                            (3, 14, False), (3, 16, True), (4, 17, True)]:
        session._queue_video_group_packet(100, ts, seq, marker, b"slice")
    assert not flushed
    now += age
    session._evict_stale_groups()
    assert flushed == [(100, 2), (100, 4)]
    assert len(broken) == 2
    assert not session._pending_groups


@pytest.fixture
def paced_video(monkeypatch):
    session = _group_session("hevc")
    session._ssrc_to_tile = {100: 0}
    session._decoder = types.SimpleNamespace(_gate=FrameQualityGate(1))
    clock = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])

    def send(seq, age, *, ts=1, marker=False):
        clock[0] = 100.0 + age
        session._queue_video_group_packet(100, ts, seq, marker, b"slice")
        session._evict_stale_groups()

    return session, send


def test_large_picture_in_progress_survives_marker_timeout(paced_video):
    session, send = paced_video
    for seq in range(600):
        send(seq, seq * 0.0005)
    assert len(session._pending_groups[(100, 1)]) == 600
    assert not session._group_repair_deadline
    gate = session._decoder._gate
    flushed = []
    def flush(key):
        flushed.append(len(session._pending_groups.pop(key)))
        session._group_arrival.pop(key)
    session._flush_group = flush
    send(600, 0.3, marker=True)
    assert not session._pending_groups
    assert flushed == [601]
    assert not gate.bad_tiles


def test_duplicates_do_not_extend_marker_timeout(paced_video):
    session, send = paced_video
    send(1, 0)
    send(1, 0.15)
    send(1, 0.21)
    assert not session._pending_groups
    assert session._decoder._gate.bad_tiles == {0}


def test_trailing_partial_picture_keeps_its_own_marker_window(paced_video):
    session, send = paced_video
    send(1, 0)
    send(3, 0.01, marker=True)
    send(4, 0.05, ts=2)
    send(5, 0.10, ts=2)
    send(6, 0.19, ts=2)
    assert (100, 1) not in session._pending_groups
    assert (100, 2) in session._pending_groups
    assert not session._group_repair_deadline


def test_unending_picture_has_an_absolute_limit(paced_video):
    session, send = paced_video
    for seq in range(12):
        send(seq, seq / 10)
    assert not session._pending_groups
    assert session._decoder._gate.bad_tiles == {0}

def test_dense_picture_nack_retries_only_unrepaired_packets_once(monkeypatch):
    session = _group_session("hevc")
    session._ssrc_to_tile = {100: 0}
    session._lost_pkts_per_tile = [0]
    now = 100.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    session._track_seq(100, 65530)
    session._queue_video_group_packet(100, 1, 65530, False, b"slice")
    session._track_seq(100, 46)
    missing = set(range(65531, 65536)) | set(range(46))
    assert session._nack_pending.pop(100) == missing
    session._tx_wakeup.clear()
    now += 0.01
    session._track_seq(100, 0)
    session._track_seq(100, 65535)
    session._evict_stale_groups()
    assert not session._tx_wakeup.is_set()
    now += 0.03
    session._evict_stale_groups()
    assert session._tx_wakeup.is_set()
    assert session._nack_pending.pop(100) == missing - {0, 65535}
    assert session._lost_pkts_per_tile == [51]
    now += 0.03
    session._evict_stale_groups()
    assert not session._nack_pending.get(100)


def test_nack_retry_does_not_reopen_expired_picture(monkeypatch):
    session = _group_session("hevc")
    session._ssrc_to_tile = {100: 0}
    now = 100.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    session._track_seq(100, 1)
    session._queue_video_group_packet(100, 1, 1, False, b"slice")
    session._track_seq(100, 3)
    session._queue_video_group_packet(100, 1, 3, True, b"slice")
    assert session._nack_pending.pop(100) == {2}
    now += 0.08
    session._evict_stale_groups()
    assert not session._pending_groups
    assert not session._nack_pending.get(100)

def test_repaired_picture_flushes_before_deadline_without_another_nack(monkeypatch):
    session = _group_session("hevc")
    session._ssrc_to_tile = {100: 0}
    clock = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    flushed = []

    def flush(key):
        flushed.append(key)
        session._pending_groups.pop(key)
        session._group_arrival.pop(key)

    session._flush_group = flush
    for seq, marker in [(1, False), (3, True)]:
        session._track_seq(100, seq)
        session._queue_video_group_packet(100, 1, seq, marker, b"slice")
    assert session._nack_pending.pop(100) == {2}
    clock[0] += 0.04
    session._evict_stale_groups()
    assert session._nack_pending.pop(100) == {2}
    clock[0] += 0.01
    session._track_seq(100, 2)
    session._queue_video_group_packet(100, 1, 2, False, b"slice")
    assert flushed == [(100, 1)]
    assert not session._group_repair_deadline
    assert not session._nack_retry

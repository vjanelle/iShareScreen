"""Decoder lifecycle rules for fresh RTP SSRC generations."""
from __future__ import annotations

import collections
import time
import types

from isharescreen.proxy.session import (
    Session,
    _DYNAMIC_SSRC_PACKET_THRESHOLD,
    _SSRC_ADOPT_STALL_S,
)


class _Decoder:
    def __init__(self) -> None:
        self.restart_calls = 0

    def restart(self) -> None:
        self.restart_calls += 1


def _session(codec: str) -> Session:
    now = time.monotonic()
    session = Session.__new__(Session)
    session._video_codec = codec
    session._ssrc_to_tile = {0x1000: 0}
    session._ssrc_blacklist = set()
    session._video_decryptor = types.SimpleNamespace(
        ssrc_counts=collections.Counter({
            0x1000: 100,
            0x2000: _DYNAMIC_SSRC_PACKET_THRESHOLD,
        }),
    )
    session._last_publish_t = now - _SSRC_ADOPT_STALL_S - 0.1
    session._last_ssrc_adopt_ts = 0.0
    session._last_decoder_restart_t = now - 1.0
    session._needs_param_harvest = False
    session._dpb_error_window = collections.deque([now])
    session._decoder = _Decoder()
    session._observed_tile_count = 1
    session.fir_calls = 0
    session.request_fir = lambda tile=None: setattr(
        session, "fir_calls", session.fir_calls + 1,
    )
    return session


def test_resize_can_request_new_encoder_immediately(monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setenv("ISS_TILES_PER_FRAME", "1")
    session = _session("hevc")
    session._needs_param_harvest = True
    session._last_fir_per_tile = {0: time.monotonic()}
    session._our_video_ssrc = 123
    session._sock_ctrl = Mock()
    session._srtcp_enc = Mock()
    session._tx_tick = 1
    session._dest_host = "localhost"
    session._config = types.SimpleNamespace(udp_ctrl_port=1234)
    session.request_fir = lambda: session._send_fir_for_tile(0, record_grayout=False)

    assert not session.request_fir()
    session._note_unknown_ssrc(0x2000)
    session._sock_ctrl.sendto.assert_called_once()
    assert not session.request_fir()


def test_single_picture_resize_accepts_only_matching_sps_before_stall(monkeypatch):
    import re
    from isharescreen.proxy.media.hwcaps import _HEVC444_SAMPLE

    monkeypatch.setenv("ISS_TILES_PER_FRAME", "1")
    session = _session("hevc")
    session._needs_param_harvest = True
    session._last_publish_t = time.monotonic()
    session._video_decryptor.ssrc_counts[0x2000] = 1
    sps = next(n for n in re.split(b"\x00\x00+\x01", _HEVC444_SAMPLE)
               if n.startswith(b"\x42"))
    packet = b"\x60\x01" + len(sps).to_bytes(2, "big") + sps
    session._runtime_canvas_w, session._runtime_canvas_h = 320, 160
    session._note_unknown_ssrc(0x2000, packet)
    assert session._ssrc_to_tile == {0x1000: 0}
    session._runtime_canvas_w = 160
    session._note_unknown_ssrc(0x2000, packet)
    assert session._ssrc_to_tile == {0x2000: 0}
    assert session.fir_calls == 0


def test_resize_skips_stall_guard_only_for_new_confirmed_source(monkeypatch):
    monkeypatch.setenv("ISS_TILES_PER_FRAME", "1")
    session = _session("hevc")
    session._last_publish_t = time.monotonic()
    session._needs_param_harvest = True
    session._pre_resize_ssrcs = {0x1000, 0x2000}
    session._note_unknown_ssrc(0x2000)
    assert session._ssrc_to_tile == {0x1000: 0}
    session._video_decryptor.ssrc_counts[0x3000] = 1
    session._note_unknown_ssrc(0x3000)
    assert session._ssrc_to_tile == {0x1000: 0}
    session._video_decryptor.ssrc_counts[0x3000] = _DYNAMIC_SSRC_PACKET_THRESHOLD
    session._note_unknown_ssrc(0x3000)
    assert session._ssrc_to_tile == {0x3000: 0}
    assert session._pre_resize_ssrcs is None
    assert session.fir_calls == 1


def test_resize_retry_is_one_shot_and_only_while_waiting():
    session = _session("hevc")
    session._needs_param_harvest = True
    session._resize_retry_at = 10
    session._retry_resize_if_due(9)
    assert session.fir_calls == 0
    session._retry_resize_if_due(10)
    session._retry_resize_if_due(11)
    assert session.fir_calls == 1
    session._resize_retry_at = 12
    session._needs_param_harvest = False
    session._retry_resize_if_due(12)
    assert session.fir_calls == 1


def test_single_picture_switch_waits_for_new_reference_before_dispatch(monkeypatch):
    monkeypatch.setenv("ISS_TILES_PER_FRAME", "1")
    session = _session("hevc")
    session._note_unknown_ssrc(0x2000)
    received = []
    session._decoder.feed_nalu = lambda nalu, *a, **kw: received.append(nalu)
    session._pending_groups = {}
    session._group_arrival = {}
    session._recently_flushed = {}
    session._tile_bytes = {}
    session._ltr_enabled = False
    sps, dependent = b"\x42\x01\x80", b"\x02\x01\x80"
    middle, root = b"\x28\x01\x00", b"\x28\x01\x80"
    for i, nalu in enumerate([dependent, sps, middle, root, dependent]):
        key = (0x2000, i)
        session._pending_groups[key] = [(i, True, nalu)]
        session._flush_group(key)
    assert received == [sps, root, dependent]


def test_avc_fresh_ssrc_always_resets_dpb_inside_restart_guard(monkeypatch):
    monkeypatch.setenv("ISS_TILES_PER_FRAME", "1")
    session = _session("avc")

    session._note_unknown_ssrc(0x2000)

    assert session._ssrc_to_tile == {0x2000: 0}
    assert session._decoder.restart_calls == 1
    assert session.fir_calls == 1


def test_tiled_hevc_fresh_ssrc_keeps_rapid_restart_guard(monkeypatch):
    monkeypatch.setenv("ISS_TILES_PER_FRAME", "4")
    session = _session("hevc")
    group = {0x2000 + i: i for i in range(4)}
    session._video_decryptor.ssrc_counts.update(
        dict.fromkeys(group, _DYNAMIC_SSRC_PACKET_THRESHOLD))

    session._note_unknown_ssrc(0x2000)

    assert session._ssrc_to_tile == group
    assert session._decoder.restart_calls == 0
    assert session.fir_calls == 1

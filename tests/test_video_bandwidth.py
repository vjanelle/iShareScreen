"""Keep the experimental rate isolated from unrelated offer fields."""
import logging
import plistlib
import struct
import zlib
from unittest.mock import Mock

import pytest

from isharescreen.proxy.protocol import offers
from isharescreen.proxy.session import Session, SessionConfig


@pytest.mark.parametrize("mbps", [60, 75, 100])
def test_mode7_rate_changes_only_one_connection_entry(monkeypatch, mbps):
    monkeypatch.setenv("ISS_VIDEO_CODEC", "hevc")
    monkeypatch.setenv("ISS_HEVC_CHROMA", "444")
    monkeypatch.setenv("ISS_TILES_PER_FRAME", "1")
    monkeypatch.delenv("ISS_VIDEO_MBPS", raising=False)
    baseline = offers._build_mediablob(7, 123, 456, hdr=True)
    audio = offers._build_mediablob(8, 123, 456)
    nearby = offers._build_mediablob(9, 123, 456)
    old = offers._build_bandwidth_entry(0, 60_000_000, 262144)
    assert baseline.count(old) == 1
    monkeypatch.setenv("ISS_VIDEO_MBPS", str(mbps))
    new = offers._build_bandwidth_entry(0, mbps * 1_000_000, 262144)
    assert offers._build_mediablob(7, 123, 456, hdr=True) == baseline.replace(old, new)
    assert offers._build_mediablob(8, 123, 456) == audio
    assert offers._build_mediablob(9, 123, 456) == nearby


def test_bad_rate_fails_before_building_offer(monkeypatch):
    monkeypatch.setenv("ISS_VIDEO_MBPS", "-1")
    with pytest.raises(ValueError, match="ISS_VIDEO_MBPS"):
        offers._bandwidth_settings(7)


def test_video_answer_reports_rates_only_when_present(caplog):
    caplog.set_level(logging.INFO)
    blob = offers._field_bytes(5, offers._field_varint(4, 3440) + offers._field_varint(5, 1368))
    assert offers._answer_bandwidth(blob) == "absent"
    assert offers._answer_bandwidth(blob + bytes([74, 3, 0])) == "unparseable"
    blob += offers._build_bandwidth_entry(0, 60_000_000, 262144)
    answer = plistlib.dumps({"avcMediaStreamNegotiatorMediaBlob": zlib.compress(blob)},
                            fmt=plistlib.FMT_BINARY)
    assert offers.extract_canvas_dims(bytes(1) + answer) == (3440, 1368, 0)
    assert "262144=60" in caplog.text


def test_large_picture_timing_uses_socket_arrival_not_decryption(monkeypatch, caplog):
    session = Session(SessionConfig(host="test", username="test", password=""))
    session._video_codec = "hevc"
    session._observed_tile_count = 1
    session._ssrc_to_tile = {42: 0}
    session._decoder = Mock()
    session._video_decryptor = Mock()
    session._sock_video = Mock()
    packets = iter(range(100))

    def receive(_size):
        seq = next(packets)
        if seq == 99:
            session._stop_evt.set()
        return struct.pack(">BBHII", 128, 228 if seq == 99 else 100, seq, 1, 42), ("test", 1)

    def decrypt(packet):
        if session._video_q.empty():
            session._stop_evt.set()
        return packet, bytes(1000)

    session._sock_video.recvfrom.side_effect = receive
    session._video_decryptor.decrypt.side_effect = decrypt
    times = iter([1 + i * 0.001 for i in range(99)] + [1.2])
    monkeypatch.setattr("isharescreen.proxy.session.time.perf_counter", lambda: next(times, 1.205))
    monkeypatch.setattr("isharescreen.proxy.session.reassemble_group", lambda *a, **kw: [])
    caplog.set_level(logging.DEBUG)
    session._video_drain_loop()
    session._stop_evt.clear()
    session._video_process_loop()
    assert "rx_span=200.0ms max_gap=102.0ms after_rx=5.0ms payload_mbps=4.0" in caplog.text

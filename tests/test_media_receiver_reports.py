"""Audio and video liveness use authenticated reports on their own legs."""
import struct
import unittest
from unittest.mock import Mock, patch

from isharescreen.proxy.session import Session, SessionConfig
from isharescreen.proxy.protocol.srtp import SRTCPEncryptor, SRTCPDecryptor
import socket


class MediaReceiverReportTests(unittest.TestCase):
    def setUp(self):
        self.audio_key = bytes(range(46))
        self.video_key = bytes(reversed(range(46)))
        self.session = Session.__new__(Session)
        session = self.session
        session._sock_ctrl = Mock()
        session._sock_video = Mock()
        session._dest_host = "192.0.2.19"
        session._config = SessionConfig(host="192.0.2.19", username="unused", password="unused")
        session._our_audio_ssrc = 0x11223344
        session._our_video_ssrc = 0x55667788
        session._audio_srtcp_enc = SRTCPEncryptor.from_blob(self.audio_key)
        session._srtcp_enc = SRTCPEncryptor.from_blob(self.video_key)
        session._ssrc_to_tile = {}
        session._max_seq = {}
        session._roc = {}
        session._server_sr = {}
        session._tx_tick = 1

    def test_audio_keepalive_is_rtcp_with_audio_key_and_ssrc(self):
        self.session._send_heartbeat()
        packet, destination = self.session._sock_ctrl.sendto.call_args.args
        decoded = SRTCPDecryptor.from_blob(self.audio_key).unprotect(packet)
        self.assertEqual(decoded, struct.pack(">BBHI", 0x80, 201, 1, 0x11223344))
        self.assertEqual(destination, ("192.0.2.19", 5900))
        self.session._sock_video.sendto.assert_not_called()

    def test_mux_routes_sender_report_and_marked_audio_separately(self):
        session = self.session
        session._srtcp_dec = SRTCPDecryptor.from_blob(self.video_key)
        report = struct.pack(">BBH6I", 0x80, 200, 6, 123, 0x1234, 0x56780000, 0, 0, 0)
        protected = session._srtcp_enc.protect(report)
        audio = bytes([0x80, 0x80 | 101]) + bytes(10)
        session._handle_audio_rtp = Mock()
        session._ctrl_q = Mock()
        session._ctrl_q.get.side_effect = [protected, audio]
        session._stop_evt = Mock()
        session._stop_evt.is_set.side_effect = [False, False, True]

        session._ctrl_process_loop()

        session._handle_audio_rtp.assert_called_once_with(audio)
        self.assertEqual(session._server_sr[123][0], 0x12345678)

    def test_video_report_uses_video_port_key_and_ssrc(self):
        self.session._send_rr_and_maybe_sr()
        self.session._sock_ctrl.sendto.assert_not_called()
        packet, destination = self.session._sock_video.sendto.call_args.args
        decoded = SRTCPDecryptor.from_blob(self.video_key).unprotect(packet)
        self.assertEqual(decoded, struct.pack(">BBHI", 0x80, 201, 1, 0x55667788))
        self.assertEqual(destination, ("192.0.2.19", 5901))

    def test_receiver_reports_continue_while_waiting_for_first_video(self):
        events = []
        clock = [0.0]

        def monotonic():
            clock[0] += 0.2
            return clock[0]

        def receive(_size):
            events.append("receive")
            raise socket.timeout()

        sock = Mock()
        sock.recvfrom.side_effect = receive
        with patch("isharescreen.proxy.session.time.monotonic", monotonic):
            Session._drain_socket_into(sock, [], max_seconds=2,
                                       on_tick=lambda: events.append("report"))
        self.assertEqual(events[0], "report")
        self.assertGreaterEqual(events.count("report"), 2)

    def test_rapid_repair_wakeups_do_not_trigger_extra_profiles(self):
        session = Mock()
        session._tx_tick = 0
        session._needs_post_layout_fir = False
        session._stop_evt.is_set.side_effect = [False] * 6 + [True]
        times = [10, 10.1, 10.2, 10.3, 10.4, 10.5, 12.2]
        with patch("isharescreen.proxy.session.time.monotonic", side_effect=times):
            Session._tx_loop(session)
        self.assertEqual(session._drain_pending_nack.call_count, 6)
        session._log_profile_snapshot.assert_called_once()
        self.assertAlmostEqual(session._log_profile_snapshot.call_args.args[0], 2.2)


if __name__ == "__main__":
    unittest.main()

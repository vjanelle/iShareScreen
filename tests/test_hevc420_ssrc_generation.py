"""A new single-picture HEVC encoder must not inherit the previous DPB."""
import os
import unittest
from unittest.mock import patch

from test_ssrc_adoption import _session


class Hevc420GenerationTests(unittest.TestCase):
    def test_resize_requests_refresh_only_without_complete_idr(self):
        from unittest.mock import Mock

        for picture, incomplete, expected in [
            (b"\x26\x01\x80", False, 0),
            (b"\x28\x01\x80", False, 0),
            (b"\x26\x01\x80", True, 1),
            (b"\x26\x01\x00", False, 1),
            (b"\x02\x01\x80", False, 1),
        ]:
            with self.subTest(picture=picture, incomplete=incomplete):
                session = _session("hevc")
                session._decoder = Mock()
                session._harvest_pps = {}
                session._needs_param_harvest = True
                session._harvest_param_sets(
                    [b"\x40\x01", b"\x42\x01", b"\x44\x01\x80", picture],
                    incomplete=incomplete,
                )
                session._decoder.restart.assert_called_once()
                self.assertEqual(session.fir_calls, expected)

    @patch.dict(os.environ, {"ISS_TILES_PER_FRAME": "1", "ISS_HEVC_CHROMA": "420"})
    def test_new_420_ssrc_resets_references_inside_rapid_restart_guard(self):
        session = _session("hevc")
        session._note_unknown_ssrc(0x2000)
        self.assertEqual(session._ssrc_to_tile, {0x2000: 0})
        self.assertEqual(session._decoder.restart_calls, 1)
        self.assertEqual(session.fir_calls, 1)

    @patch.dict(os.environ, {"ISS_TILES_PER_FRAME": "1", "ISS_HEVC_CHROMA": "444"})
    def test_single_picture_444_resets_references_too(self):
        session = _session("hevc")
        session._note_unknown_ssrc(0x2000)
        self.assertEqual(session._decoder.restart_calls, 1)
        self.assertEqual(session.fir_calls, 1)

    @patch.dict(os.environ, {"ISS_TILES_PER_FRAME": "1", "ISS_HEVC_CHROMA": "420"})
    def test_resize_waits_for_new_parameter_sets_before_restarting(self):
        session = _session("hevc")
        session._needs_param_harvest = True
        session._note_unknown_ssrc(0x2000)
        self.assertEqual(session._decoder.restart_calls, 0)
        self.assertEqual(session.fir_calls, 1)


if __name__ == "__main__":
    unittest.main()

from unittest.mock import Mock, patch

import pytest

from isharescreen.proxy.control import encode_control_message, take_json_lines
from isharescreen.proxy.media.hevc import HevcDecoder
from isharescreen.proxy.session import Session, SessionConfig


def test_control_messages_survive_partial_and_malformed_lines():
    message = {"action": "fir", "tile": 0}
    wire = encode_control_message(message)
    messages, rest = take_json_lines(wire + b"bad\n[]\n\xff\n" + wire[:-2])
    assert messages == [message]
    assert take_json_lines(rest + wire[-2:]) == ([message], b"")


@pytest.mark.parametrize("browser", [True, False])
def test_network_snapshot_rates(browser):
    session = Session(SessionConfig(host="test", username="user", password=""))
    session._control = Mock()
    if browser:
        session._decoder = None
        session._rx_pkts_video = 50
        with patch("isharescreen.proxy.session.time.monotonic", return_value=10):
            session._log_profile_snapshot(2)
        session._control.publish_snapshot.assert_not_called()
    else:
        session._decoder = HevcDecoder(num_tiles=1)
    session._rx_pkts_video += 100
    session._rx_bytes_video += 1_000_000
    session._rx_pkts_ctrl += 10
    session._rx_bytes_ctrl += 1000
    with patch("isharescreen.proxy.session.time.monotonic", return_value=12):
        session._log_profile_snapshot(2)
    snapshot = session._control.publish_snapshot.call_args.args[0]
    assert snapshot["rx"]["video_pps"] == 50
    assert snapshot["rx"]["video_mbps"] == 4
    assert snapshot["rx"]["ctrl_pps"] == 5
    assert snapshot["rx"]["ctrl_kbps"] == 4
    assert len(snapshot["tiles"]) == (0 if browser else 1)


def test_frame_rates_reset_on_restart_or_tile_change():
    assert Session._frame_rates([20, 30], [10, 12], 2) == [5, 9]
    assert Session._frame_rates([20, 2], [10, 12], 2) == [10, 1]
    assert Session._frame_rates([20], [10, 12], 2) == [10]

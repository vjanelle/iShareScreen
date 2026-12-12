import socket
import sys
from unittest.mock import Mock

import pytest

from isharescreen.proxy.session import Session, SessionConfig


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UDP exclusivity")
def test_second_viewer_cannot_share_the_media_endpoint():
    first = Session._bind_udp("127.0.0.1", 0)
    second = None
    try:
        with pytest.raises(OSError):
            second = Session._bind_udp("127.0.0.1", first.getsockname()[1])
    finally:
        first.close()
        if second is not None:
            second.close()


def test_failed_bind_closes_the_unowned_socket(monkeypatch):
    fake = Mock()
    fake.bind.side_effect = OSError("already in use")
    monkeypatch.setattr(socket, "socket", lambda *args: fake)
    with pytest.raises(OSError):
        Session._bind_udp("127.0.0.1", 5901)
    fake.close.assert_called_once()


@pytest.mark.parametrize("leg", ["video", "ctrl"])
def test_udp_receiver_survives_windows_port_unreachable(leg):
    session = Session(SessionConfig(host="test", username="test", password=""))
    reset = OSError(10054, "port unreachable during media restart")
    reset.winerror = 10054
    packet = b"\x80\x65media"
    reads = iter([reset, (packet, ("127.0.0.1", 5901))])

    def receive(_size):
        try:
            result = next(reads)
        except StopIteration:
            session._stop_evt.set()
            raise socket.timeout()
        if isinstance(result, Exception):
            raise result
        return result

    fake = Mock()
    fake.recvfrom.side_effect = receive
    setattr(session, "_sock_" + leg, fake)
    getattr(session, "_" + leg + "_drain_loop")()

    queued = getattr(session, "_" + leg + "_q").get_nowait()
    if leg == "video":
        received_at, queued = queued
        assert isinstance(received_at, float)
    assert queued == packet
    assert getattr(session, "_rx_pkts_" + leg) == 1


@pytest.mark.parametrize("leg", ["video", "ctrl"])
def test_udp_receiver_stops_on_a_closed_socket(leg, caplog):
    session = Session(SessionConfig(host="test", username="test", password=""))
    fake = Mock()
    fake.recvfrom.side_effect = OSError(10038, "socket closed")
    setattr(session, "_sock_" + leg, fake)

    getattr(session, "_" + leg + "_drain_loop")()

    fake.recvfrom.assert_called_once()
    assert "UDP receive stopped" in caplog.text

import socket
from unittest.mock import Mock

import pytest

from isharescreen.proxy.wisp.notifications import Listener, accept
from isharescreen.proxy.wisp.protocol import launch_args

EVENT = b"ISS1 4A8DCC81-E11A-4463-A4F4-C995BB123456\n"


def test_only_random_id():
    assert accept(EVENT)
    assert not accept(b"New message")
    assert not accept(EVENT + b"extra text")
    assert not accept(b"ISS1 " + bytes(36))


def test_loopback_dedup_and_source():
    with Listener("127.0.0.1", "127.0.0.1", 0) as alerts, socket.socket(type=socket.SOCK_DGRAM) as tx:
        addr = alerts.sock.getsockname()
        tx.sendto(EVENT, addr)
        assert alerts.poll(1)
        tx.sendto(EVENT.lower(), addr)
        tx.sendto(EVENT, addr)
        assert not alerts.poll(8)
        alerts.peer = "127.0.0.2"
        tx.sendto(EVENT.replace(b"123456", b"654321"), addr)
        assert not alerts.poll(15)


def test_cannot_listen_on_lan_or_wildcard():
    for local in ("0.0.0.0", "192.168.1.2", "::"):
        with pytest.raises(ValueError):
            Listener(local, "100.90.80.70", 0)


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows alerts")
def test_notification_launch(monkeypatch):
    from isharescreen import cli
    from isharescreen.frontend.desktop import wisp
    from isharescreen.gui.native_session import wisp_command
    host, app = "mac", "com.apple.MobileSMS"
    args = launch_args(host, app, notifications=True)
    assert "--notifications" in args
    assert "--notifications" not in launch_args(host, app)
    assert wisp_command(host, app, frozen=True, notifications=True)[2:] == args
    run = Mock(return_value=0)
    monkeypatch.setattr(wisp, "run", run)
    monkeypatch.setattr(cli, "_setup_logging", lambda _: None)
    assert cli.main(args) == 0
    run.assert_called_once_with(host, app, notifications=True)

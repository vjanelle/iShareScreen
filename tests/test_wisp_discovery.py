import socket
import time
from unittest.mock import Mock

import pytest

from isharescreen.proxy.wisp import session
from isharescreen.proxy.wisp.protocol import message, pack, string


def entry(wid, app, name):
    return pack("I", wid) + string(app) + string(name) + string("Private") + pack("HHB", 800, 600, 0)


def test_list_apps(monkeypatch):
    viewer, mac = socket.socketpair()
    monkeypatch.setattr(session, "available_peer", lambda host: "127.0.0.1")
    monkeypatch.setattr(session, "connect", lambda peer: viewer)
    with mac:
        mac.settimeout(2)
        data = (pack("H", 4) + entry(9, "a.b", "Messages") + entry(8, "a.b", "Messages")
                + entry(5, "pid:456", "Transient") + entry(0, "c.d", "Calendar"))
        mac.sendall(message(110, pack("HII", 2, 0, 123) + string("Mac")) + message(102, data))
        assert session.list_apps("mac") == [("c.d", "Calendar"), ("a.b", "Messages")]
        with mac.makefile("rb") as commands:
            assert commands.read() == session.hello() + message(11)


def test_app_picker(qt_application, monkeypatch):
    from isharescreen.gui import native_connect

    monkeypatch.setattr(native_connect, "load_last", lambda: None)
    monkeypatch.setattr(session, "list_apps", lambda host: [("com.apple.MobileSMS", "Messages")])
    window = native_connect.ConnectWindow()
    try:
        window.connection.setCurrentIndex(1)
        window.host.setText("mac")
        monkeypatch.setattr(window.app_menu, "popup", lambda pos: None)
        window.pick_app.click()
        end = time.monotonic() + 3
        while not window.pick_app.isEnabled():
            qt_application.processEvents()
            assert time.monotonic() < end
        action, = window.app_menu.actions()
        assert "Messages" in action.text()
        action.trigger()
        assert window.bundle.text() == "com.apple.MobileSMS"
        window._show_apps("other", [("c.d", "Calendar")], "")
        assert window.app_menu.actions() == [action]
    finally:
        window.close()


@pytest.mark.parametrize("kind", [106, 112])
def test_reconnect_after_window_loss(monkeypatch, kind):
    client = session.Session("mac", "a.b", (800, 600, 1))
    peers = iter(["127.0.0.1", session.Busy("busy"), "127.0.0.1"])
    probe = Mock(side_effect=peers)
    monkeypatch.setattr(session, "available_peer", probe)
    monkeypatch.setattr(session, "connect", lambda peer: socket.socket())
    monkeypatch.setattr(session, "RETRIES", (0, 0))
    opened = []

    def serve(tcp):
        selection = client.selection
        opened.append(selection.launch)
        if len(opened) == 1:
            selection.listed(pack("H", 1) + entry(10, "a.b", "App"))
            selection.opened(pack("HI", 7, 10) + string("a.b") + string("App"))
            data = pack("H", 7) if kind == 106 else pack("HBI", 7, 1, 10)
            client.control(tcp, kind, data, time.monotonic())
        else:
            assert selection.listed(pack("H", 0)) is None
            assert selection.listed(pack("H", 1) + entry(20, "a.b", "App")) == message(21, pack("I", 20))

    monkeypatch.setattr(client, "serve", serve)
    client.thread.start()
    client.thread.join(2)
    client.stop.set()
    assert not client.thread.is_alive(), client.view[1]
    assert opened == [True, False]
    assert probe.call_count == 3

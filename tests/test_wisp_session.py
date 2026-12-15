from unittest.mock import Mock, call

import pytest

from isharescreen.proxy.wisp.session import Selection, Stop
from isharescreen.proxy.wisp.protocol import string, pack, message


@pytest.mark.parametrize("reply", [False, True])
def test_messages_sizes_display_before_window_and_coalesces_changes(reply):
    from isharescreen.proxy.wisp.session import MESSAGES, Session, messages_screen

    client = Session("mac", MESSAGES, messages_screen(960, 680, 1))
    assert client.screen == (960, 705, 1)
    client.selection = Selection(MESSAGES, False)
    client.selection.stream = 7
    client.resize_id = 0
    client.view = (client.epoch, "", object(), ())
    tcp = Mock()

    def resize(w, h, now):
        client.submit(client.epoch, 14, pack("HH", w, h))
        client.send_commands(tcp, now)

    resize(960, 680, 0)
    resize(1200, 800, 1)
    resize(1150, 750, 1.1)
    resize(1000, 700, 1.2)
    expected = [
        call(message(14, pack("HHHI", 7, 960, 705, 1))),
        call(message(13, pack("HHB", 1200, 825, 1))),
    ]
    assert tcp.sendall.call_args_list == expected
    for now in (4, 7):
        if reply:
            now = now / 2
            client.control(tcp, 100, pack("5H", 7, 960, 680, 1920, 1360) +
                           string("") + pack("BI", 255, 1), now)
        client.send_commands(tcp, now)
    client.send_commands(tcp, 10)
    assert tcp.sendall.call_args_list == expected + [
        call(message(13, pack("HHB", 1000, 725, 1))),
        call(message(14, pack("HHHI", 7, 1000, 725, 2))),
    ]


def entries(*ids, app="a.b"):
    return pack("H", len(ids)) + b"".join(
        pack("I", i) + string(app) + string("A") + string("Test") + pack("HHB", 800, 600, 0)
        for i in ids)


def test_select_and_verify():
    s = Selection("a.b", True)
    assert s.listed(entries()) == message(24, string("a.b"))
    assert not s.listed(entries())
    assert not s.listed(entries(1, 2))
    assert s.choose(2) == message(21, pack("I", 2))
    with pytest.raises(Stop):
        s.opened(pack("HI", 1, 2) + string("other") + string("A"))
    with pytest.raises(Stop):
        s.opened(pack("HI", 1, 3) + string("a.b") + string("A"))
    assert s.opened(pack("HI", 1, 2) + string("a.b") + string("A")) == 1


def test_no_reopen_on_reconnect_or_zero_window():
    s = Selection("a.b", False)
    assert not s.listed(entries(0))
    assert s.listed(entries(99)) == message(21, pack("I", 99))
    with pytest.raises(Stop):
        s.closed(pack("HBI", 0, 3, 99))
    with pytest.raises(ValueError):
        Selection("pid:45", True)


@pytest.mark.parametrize("kind,payload,probe", [
    (114, string("Denied"), False),
    (110, pack("HII", 1, 0, 3) + string("Mac"), False),
    (113, pack("HBBB", 2, 2, 0, 1) + string("Mac"), True),
])
def test_refusal_version_and_occupancy(kind, payload, probe):
    import socket
    from isharescreen.proxy.wisp.session import handshake
    viewer, host = socket.socketpair()
    with viewer, host:
        host.sendall(message(kind, payload))
        with pytest.raises(Stop):
            handshake(viewer, probe)


@pytest.mark.parametrize("stream", [0, 7])
def test_virtual_display_failure_requires_manual_retry(stream):
    s = Selection("com.apple.MobileSMS", True)
    s.requested = 9
    s.stream = stream
    with pytest.raises(Stop, match="virtual display"):
        s.closed(pack("HBI", stream, 240, 9))


@pytest.mark.parametrize("app,features", [("a.b", 0), ("com.apple.MobileSMS", 0x10000000)])
def test_loopback(monkeypatch, wisp_frame, caplog, app, features):
    import socket
    import time
    from isharescreen.proxy.wisp import session
    caplog.set_level("DEBUG", logger=session.__name__)
    frame = wisp_frame()
    monkeypatch.setattr(session, "RETRIES", ())
    with socket.socket() as listener, socket.socket(type=socket.SOCK_DGRAM) as udp:
        listener.bind(("127.0.0.1", 0))
        udp.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(3)
        udp.settimeout(3)
        monkeypatch.setattr(session, "TCP_PORT", listener.getsockname()[1])
        monkeypatch.setattr(session, "UDP_PORT", udp.getsockname()[1])
        client = session.Session("127.0.0.1", app, (1600, 1000, 2))
        if features:
            client.screen = (800, 625, 2)
        client.thread.start()
        probe, _ = listener.accept()
        with probe:
            probe.settimeout(3)
            with probe.makefile("rb") as reader:
                assert reader.read(5) == bytes.fromhex("000317 0002")
            probe.sendall(message(113, pack("HBBB", 2, 0, 0, 2) + string("Mac")))
        tcp, _ = listener.accept()
        tcp.settimeout(3)

        def wait_for(condition):
            end = time.monotonic() + 3
            while not condition():
                assert time.monotonic() < end, client.view[1]
                time.sleep(.01)

        def read_until(wanted):
            while True:
                length = int.from_bytes(source.read(2), "big")
                assert length and length <= 65535
                data = source.read(length)
                if data[0] == wanted:
                    return data[1:]

        with tcp, tcp.makefile("rb") as source:
            try:
                assert read_until(20)[:6] == pack("HI", 2, features)
                tcp.sendall(message(110, pack("HII", 2, features, 3) + string("A")))
                assert read_until(13) == pack("HHB", 1600, 1000, 2)
                datagram, addr = udp.recvfrom(100)
                assert datagram == pack("BI", 1, 3)
                udp.sendto(pack("BI", 5, 3), addr)
                read_until(11)
                tcp.sendall(message(102, entries(9, app=app)))
                assert read_until(21) == pack("I", 9)
                tcp.sendall(message(111, pack("HI", 7, 9) + string(app) + string("A")))
                assert read_until(7) == pack("H", 7)
                udp.sendto(pack("BHIHH", 3, 7, 1, 0, 1) + frame, addr)
                wait_for(lambda: client.view[2] is not None)
                old = client.view[0]
                client.submit(old, 14, pack("HH", 800, 600))
                assert read_until(14) == pack("HHHI", 7, 800, 600, 1)
                tcp.sendall(message(104, string("Locked")))
                wait_for(lambda: client.view[1] == "Locked")
                assert client.view[2] is None
                client.submit(old, 6, pack("HBI", 36, 1, 0))
                tcp.sendall(message(104, string("")))
                wait_for(lambda: client.view[1] == "Resuming")
                assert client.view[2] is None
                udp.sendto(pack("BHIHH", 3, 7, 2, 0, 1) + frame, addr)
                wait_for(lambda: client.view[2] is not None)
                udp.sendto(pack("BHIHH", 3, 7, 3, 0, 1) + b"bad", addr)
                wait_for(lambda: client.view[2] is None)
                udp.sendto(pack("BHIHH", 3, 7, 4, 0, 1) + frame, addr)
                wait_for(lambda: client.view[2] is not None)
                client.submit(client.view[0], 6, pack("HBI", 8, 1, 0))
                assert read_until(6) == pack("HHBI", 7, 8, 1, 0)
                wait_for(lambda: "Keyboard input sent" in caplog.text)
                # An idle app may need a keyframe to report its input counter.
                assert read_until(7) == pack("H", 7)
                reported = frame[:10] + pack("I", 1) + frame[14:]
                udp.sendto(pack("BHIHH", 3, 7, 5, 0, 1) + reported, addr)
                wait_for(lambda: "Host input counter reached" in caplog.text)
            finally:
                client.stop.set()
                client.thread.join(3)
            assert read_until(6) == pack("HHBI", 7, 8, 0, 0)
            assert read_until(22) == pack("H", 7)


def test_busy_host_never_receives_hello(monkeypatch):
    from isharescreen.proxy.wisp import session
    import socket
    import time
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(3)
        monkeypatch.setattr(session, "TCP_PORT", listener.getsockname()[1])
        client = session.Session("127.0.0.1", "a.b", (800, 600, 1))
        client.thread.start()
        try:
            for _ in range(2):
                probe, _ = listener.accept()
                with probe:
                    probe.settimeout(3)
                    with probe.makefile("rb") as reader:
                        assert reader.read(5) == bytes.fromhex("000317 0002")
                    probe.sendall(message(113, pack("HBBB", 2, 2, 1, 2) + string("Mac")))
                end = time.monotonic() + 3
                while "Another viewer" not in client.view[1]:
                    assert time.monotonic() < end
                    time.sleep(.01)
                client.retry.set()
        finally:
            client.stop.set()
            client.thread.join(3)

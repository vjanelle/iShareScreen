import pytest

from isharescreen.proxy.wisp.protocol import Parser, hello, windows


def test_swift_hello_and_partial_reads():
    wire = bytes.fromhex("000a14 0002 00000000 0001 41")
    assert hello("A") == wire
    parser = Parser()
    assert not parser.feed(wire[:1])
    assert not parser.feed(wire[1:6])
    assert parser.feed(wire[6:] + b"\x00\x01\xff" + wire) == [(20, wire[3:])] * 2
    with pytest.raises(ValueError):
        parser.feed(b"\0\0")


def test_window_list():
    data = bytes.fromhex("0001 0000002a 0003 612e62 0001 41 0000 0320 0258 01")
    assert windows(data)[0].app == "a.b"
    with pytest.raises(ValueError):
        windows(data[:-1])

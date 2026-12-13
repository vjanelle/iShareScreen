from isharescreen.proxy.wisp.video import Receiver, access_unit
from isharescreen.proxy.wisp.protocol import pack


def chunk(index, data, number=1, count=2, kind=3):
    return pack("BHIHH", kind, 7, number, index, count) + data


def test_parity_and_duplicates():
    r = Receiver(7)
    first = b"a" * 1100
    assert not r.feed(chunk(1, b"x"), 0)
    assert not r.feed(chunk(1, b"x"), 0)
    parity = bytes([97 ^ 120]) + first[1:]
    assert r.feed(chunk(0, pack("BI", 4, 1101) + parity, kind=4), 0) == [first + b"x"]
    assert not r.feed(chunk(0, first), 0)
    assert not r.feed(chunk(0, first, 2, 65535), 0)
    assert not r.feed(chunk(1, first + b"x", 2), 0)


def test_multiple_slices():
    frame = pack("H", 7) + bytes(25) + bytes.fromhex("0102 000167 000168 0000000165 0000000165")
    assert access_unit(frame, 7) == ("h264", True, b"".join(
        b"\0\0\0\1" + bytes([x]) for x in (103, 104, 101, 101)))


def test_missing_chunks_and_expiry():
    r = Receiver(7)
    r.feed(chunk(2, b"a", count=3), 0)
    assert r.poll(.03) == [bytes.fromhex("000d08 0007 00000001 0002 0000 0001")]
    assert not r.feed(chunk(1, bytes(1100), count=3), .04)
    assert r.feed(chunk(0, bytes(1100), count=3), .05) == [bytes(2200) + b"a"]
    assert not r.feed(chunk(0, b"later", 3, 1), .06)
    assert r.poll(.1)[0].endswith(bytes.fromhex("00000002 ffff"))
    r.poll(.7)
    assert r.lost and not r.frames
    assert not r.feed(chunk(0, b"old", 2, 1), .8)
    assert r.feed(chunk(0, b"new", 4, 1), .9) == [b"new"]


def test_decode_and_resize(wisp_frame):
    from isharescreen.proxy.wisp.video import Decoder
    decoder = Decoder(7)
    for codec, width in [("h264", 64), ("h264", 96), ("hevc", 128)]:
        frame = wisp_frame(codec, width)
        assert decoder.decode(frame).width == width
        assert decoder.codec == codec
    assert decoder.decode(frame[:-1]) is None
    assert decoder.waiting
    assert decoder.decode(frame).width == 128


def test_keyframe_overtakes_loss(wisp_frame):
    r = Receiver(7)
    r.feed(chunk(0, bytes(1100)), 0)
    key = wisp_frame()
    assert r.feed(chunk(0, key, 2, 1), .01) == [key]
    assert not r.frames and r.lost

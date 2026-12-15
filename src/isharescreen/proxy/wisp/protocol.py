"""WispCommon/Protocol.swift v2, network byte order on both transports."""
import re
import struct
from typing import NamedTuple


def pack(fmt, *values):
    return struct.pack(">" + fmt, *values)


def string(value):
    data = value.encode()
    if len(data) > 200:
        raise ValueError("Wisp string too long")
    return pack("H", len(data)) + data


def message(kind, payload=b""):
    return pack("HB", len(payload) + 1, kind) + payload


# Private Wisp v2 extension negotiated with vjanelle/wisp (c3c504b).
PINNED_MESSAGES = 1 << 28
DISPLAY_UNAVAILABLE = 240


def hello(name="iShareScreen", *, features=0):
    # No clipboard or automatic following.
    return message(20, pack("HI", 2, features) + string(name))


def validate_app(app):
    if len(app) > 200 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*(?:\.[A-Za-z0-9-]+)*", app):
        raise ValueError("Enter a stable Mac bundle ID.")


def launch_args(host, app, *, notifications=False):
    validate_app(app)
    if not re.fullmatch(r"[a-zA-Z0-9:][a-zA-Z0-9.:-]*", host):
        raise ValueError("Enter a Mac MagicDNS name or Tailscale IP.")
    args = ["wisp", "--host", host, "--app", app]
    if notifications:
        if app != "com.apple.MobileSMS":
            raise ValueError("Message notifications require com.apple.MobileSMS.")
        args.append("--notifications")
    return args


class Parser:
    def __init__(self):
        self.buf = bytearray()

    def feed(self, data):
        self.buf.extend(data)
        out = []
        pos = 0
        while len(self.buf) - pos >= 2:
            size = struct.unpack_from(">H", self.buf, pos)[0]
            if not size:
                raise ValueError("Empty Wisp message")
            end = pos + 2 + size
            if end > len(self.buf):
                break
            kind = self.buf[pos + 2]
            if kind in (20, 100, 101, 102, 103, 104, 105, 106, 108, 110, 111, 112, 113, 114):
                out.append((kind, bytes(self.buf[pos + 3:end])))
            pos = end
        del self.buf[:pos]
        return out


class Reader:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def take(self, size):
        start = self.pos
        self.pos += size
        if self.pos > len(self.data):
            raise ValueError("Truncated Wisp data")
        return self.data[start:self.pos]

    def read(self, fmt):
        fmt = ">" + fmt
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))

    def text(self):
        return self.take(self.read("H")[0]).decode()


class Window(NamedTuple):
    id: int
    app: str
    name: str
    title: str
    width: int
    height: int
    shared: bool


def windows(data):
    r = Reader(data)
    return [Window(r.read("I")[0], r.text(), r.text(), r.text(), *r.read("HH?"))
            for _ in range(r.read("H")[0])]

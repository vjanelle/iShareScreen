"""Reassemble Wisp v2 datagrams before feeding complete access units to FFmpeg."""
import struct
from dataclasses import dataclass, field

import av

from ..media.decode_common import _av_frame_to_tile
from .protocol import Reader, message, pack

CHUNK = 1100
MAX_CHUNKS = 4096
MASK = 0xffffffff


@dataclass
class Partial:
    count: int
    chunks: dict = field(default_factory=dict)
    parity: dict = field(default_factory=dict)
    group: int = 0
    length: int = 0

    def repair(self, group):
        if group not in self.parity:
            return
        start = group * self.group
        indices = range(start, min(start + self.group, self.count))
        missing = [i for i in indices if i not in self.chunks]
        if len(missing) > 1:
            return
        xor = self.parity.pop(group)
        if missing:
            index = missing[0]
            for i in indices:
                if i != index:
                    xor ^= int.from_bytes(self.chunks[i], "little")
            self.chunks[index] = xor.to_bytes(CHUNK, "little")[:self.length - index * CHUNK]


class Receiver:
    def __init__(self, stream):
        self.stream = stream
        self.frames = {}
        self.expected = None
        self.since = None
        self.again = 0
        self.lost = False

    def feed(self, packet, now):
        if len(packet) < 12:
            return []
        kind, stream, number, index, count = struct.unpack_from(">BHIHH", packet)
        if stream != self.stream or not 0 < count <= MAX_CHUNKS or index >= count:
            return []
        if kind == 3:
            if len(packet) > 11 + CHUNK or (index < count - 1 and len(packet) != 11 + CHUNK):
                return []
        elif kind == 4 and len(packet) == 16 + CHUNK:
            group, length = struct.unpack_from(">BI", packet, 11)
            if not group or index * group >= count or (length + CHUNK - 1) // CHUNK != count:
                return []
        else:
            return []
        if self.expected is None:
            self.expected = number
        gap = (number - self.expected) & MASK
        if gap >= 1 << 31:
            return []
        if gap >= 8:  # cap both in-flight memory and reference-chain latency
            self.frames.clear()
            self.expected = number
            self.since = None
            self.lost = True
        frame = self.frames.get(number)
        if not frame:
            frame = self.frames[number] = Partial(count)
        if frame.count != count:
            return []
        if kind == 3:
            frame.chunks.setdefault(index, packet[11:])
            if frame.group:
                frame.repair(index // frame.group)
        else:
            if frame.group and (frame.group, frame.length) != (group, length):
                return []
            frame.group, frame.length = group, length
            frame.parity[index] = int.from_bytes(packet[16:], "little")
            frame.repair(index)
        # A complete intra frame supersedes every missing reference before it.
        if number != self.expected and len(frame.chunks) == count:
            first = frame.chunks[0]
            if len(first) > 27 and first[27] & 1 and first[:2] == pack("H", stream):
                self.frames = {n: f for n, f in self.frames.items()
                               if ((n - number) & MASK) < 8}
                self.expected = number
                self.lost = True
        out = []
        while (head := self.frames.get(self.expected)) and len(head.chunks) == head.count:
            out.append(b"".join(head.chunks[i] for i in range(head.count)))
            del self.frames[self.expected]
            self.expected = (self.expected + 1) & MASK
            self.since = None
        if self.frames and self.since is None:
            self.since = now
            self.again = now + .025
        return out

    def poll(self, now):
        if self.since is None or now < self.again:
            return []
        if now - self.since >= .5:
            newest = max(self.frames, key=lambda n: (n - self.expected) & MASK)
            self.expected = (newest + 1) & MASK
            self.frames.clear()
            self.since = None
            self.lost = True
            return []
        self.again = now + .1
        head = self.frames.get(self.expected)
        missing = [] if not head else [i for i in range(head.count) if i not in head.chunks]
        return [message(8, pack("HIH", self.stream, self.expected, len(missing) or 0xffff)
                        + pack(f"{len(missing)}H", *missing))]


def access_unit(data, stream):
    r = Reader(data)
    if r.read("H")[0] != stream:
        raise ValueError("Wrong frame stream")
    r.take(25)  # remainder of v2 FrameTag, including capture and encode timings
    flags, = r.read("B")
    key = bool(flags & 1)
    out = bytearray()

    def nal(size):
        if not size:
            raise ValueError("Empty NAL unit")
        out.extend(b"\0\0\0\1")
        out.extend(r.take(size))

    if key:
        for _ in range(r.read("B")[0]):
            nal(r.read("H")[0])
    while True:
        nal(r.read("I")[0])
        if r.pos == len(data):
            break
    return "hevc" if flags & 2 else "h264", key, bytes(out)


class Decoder:
    def __init__(self, stream):
        self.stream = stream
        self.reformatter = [None]
        self.formats = set()
        self.reset()

    def reset(self):
        self.codec = self.context = None
        self.waiting = True

    def decode(self, data):
        try:
            codec, key, sample = access_unit(data, self.stream)
            if codec != self.codec:
                self.reset()
            if self.waiting:
                if not key:
                    return
                self.context = av.CodecContext.create(codec, "r")
                self.context.thread_count = 1  # an idle window may send only one frame
                self.codec = codec
            frames = self.context.decode(av.Packet(sample))
            if not frames:
                return
            tile, damaged = _av_frame_to_tile(frames[-1], self.reformatter, self.formats)
            if damaged or tile is None:
                self.reset()
                return
            self.waiting = False
            return tile
        except (ValueError, av.FFmpegError):
            self.reset()

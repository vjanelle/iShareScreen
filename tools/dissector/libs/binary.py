"""Bounds-checked big-endian values used by the protocol parsers."""
from __future__ import annotations

import struct


def be_u16(data: bytes, off: int) -> int | None:
    if off + 2 > len(data):
        return None
    return struct.unpack_from(">H", data, off)[0]


def be_u32(data: bytes, off: int) -> int | None:
    if off + 4 > len(data):
        return None
    return struct.unpack_from(">I", data, off)[0]


def be_u64(data: bytes, off: int) -> int | None:
    if off + 8 > len(data):
        return None
    return struct.unpack_from(">Q", data, off)[0]


def be_f32(data: bytes, off: int) -> float | None:
    if off + 4 > len(data):
        return None
    return struct.unpack_from(">f", data, off)[0]


def be_f64(data: bytes, off: int) -> float | None:
    if off + 8 > len(data):
        return None
    return struct.unpack_from(">d", data, off)[0]


def be_i32(data: bytes, off: int) -> int | None:
    if off + 4 > len(data):
        return None
    return struct.unpack_from(">i", data, off)[0]

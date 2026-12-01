"""Read the Windows SDR white setting for the monitor containing a viewer.

DISPLAYCONFIG_SDR_WHITE_LEVEL is in units of 80 nits / 1000. Querying it
does not change system HDR or brightness settings. Structures use fixed
Win32 widths so this module remains importable on non-Windows test hosts.
"""
from __future__ import annotations

import ctypes as c
import logging
import time

log = logging.getLogger(__name__)
U32 = c.c_uint32


class _Luid(c.Structure):
    _fields_ = [("low", U32), ("high", c.c_int32)]


class _Header(c.Structure):
    _fields_ = [("type", U32), ("size", U32), ("adapter", _Luid), ("id", U32)]


class _Source(c.Structure):
    _fields_ = [("adapter", _Luid), ("id", U32), ("mode", U32), ("status", U32)]


class _Target(c.Structure):
    _fields_ = [("adapter", _Luid), ("id", U32), ("mode", U32),
                ("technology", U32), ("rotation", U32), ("scaling", U32),
                ("refresh", U32 * 2), ("scanline", U32),
                ("available", c.c_int32), ("status", U32)]


class _Path(c.Structure):
    _fields_ = [("source", _Source), ("target", _Target), ("flags", U32)]


class _Name(c.Structure):
    _fields_ = [("header", _Header), ("name", c.c_wchar * 32)]


class _White(c.Structure):
    _fields_ = [("header", _Header), ("level", U32)]


class _Monitor(c.Structure):
    _fields_ = [("size", U32), ("rect", c.c_int32 * 4),
                ("work", c.c_int32 * 4), ("flags", U32), ("device", c.c_wchar * 32)]


def _monitor_name(hwnd: int) -> str:
    user = c.WinDLL("user32")
    user.MonitorFromWindow.argtypes = [c.c_void_p, U32]
    user.MonitorFromWindow.restype = c.c_void_p
    user.GetMonitorInfoW.argtypes = [c.c_void_p, c.POINTER(_Monitor)]
    monitor = _Monitor()
    monitor.size = c.sizeof(monitor)
    handle = user.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
    if not user.GetMonitorInfoW(handle, c.byref(monitor)):
        raise OSError("GetMonitorInfoW failed")
    return monitor.device


def _white_levels() -> dict[str, float]:
    user = c.WinDLL("user32")
    for _ in range(3):  # A display can change between the size and data query.
        pc, mc = U32(), U32()
        result = user.GetDisplayConfigBufferSizes(2, c.byref(pc), c.byref(mc))
        if result:
            raise OSError(result, "GetDisplayConfigBufferSizes failed")
        paths = (_Path * pc.value)()
        # DISPLAYCONFIG_MODE_INFO is 64 bytes with 8-byte alignment.
        modes = (c.c_uint64 * (8 * mc.value))()
        result = user.QueryDisplayConfig(2, c.byref(pc), paths, c.byref(mc), modes, None)
        if result == 122:  # ERROR_INSUFFICIENT_BUFFER
            continue
        if result:
            raise OSError(result, "QueryDisplayConfig failed")
        levels = {}
        for path in paths[:pc.value]:
            name = _Name(_Header(1, c.sizeof(_Name), path.source.adapter, path.source.id))
            white = _White(_Header(11, c.sizeof(_White), path.target.adapter, path.target.id))
            if (user.DisplayConfigGetDeviceInfo(c.byref(name)) == 0
                    and user.DisplayConfigGetDeviceInfo(c.byref(white)) == 0
                    and white.level > 0):
                levels[name.name] = white.level * 80.0 / 1000.0
        return levels
    raise OSError("Display configuration kept changing")


class WindowsHdrLuminance:
    def __init__(self):
        self._updated = float("-inf")
        self._levels = {}
        self._warned = False

    def for_window(self, hwnd: int) -> float:
        try:
            now = time.monotonic()
            if now - self._updated >= 1.0:
                self._updated = now
                self._levels = _white_levels()
            return self._levels.get(_monitor_name(hwnd), 203.0)
        except (OSError, AttributeError):
            if not self._warned:
                log.warning("Could not read Windows SDR white level; using 203 nits (override with --hdr-white-nits)")
                self._warned = True
            return 203.0

"""Media Foundation-native HEVC 4:4:4 decoder (Windows) — a drop-in for `HevcDecoder`.

Adapted from Tinnci's https://github.com/renegadelink/iShareScreen/pull/38.

The Windows HEVC Video Extensions transform outputs D3D11 textures in
AYUV (8-bit) or Y410 (10-bit) format. Copy them to the viewer's planar
TileFrame layout before releasing the transform's surface.

One shared MFT session decodes all tiles' NALUs in arrival order (matching
`HevcDecoder` and `VTHevcDecoder` for cross-tile POC references). Sample times
tag each input NALU with `(seq, tile_idx)` so emitted frames route back to
their originating tile. Windows-only; import-guarded via `available()`.
"""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np

from .hwcaps import _HEVC444_SAMPLE
from .nalu import IDR_RANGE
from .quality_gate import FrameQualityGate
from .tiles import TileFrame, iter_burst_nalus

log = logging.getLogger(__name__)

_IS_WIN32 = sys.platform == "win32"


if _IS_WIN32:
    from ctypes import wintypes

    _ole32 = ctypes.OleDLL("ole32")
    _ole32.CoUninitialize.restype = None
    _ole32.CoTaskMemFree.restype = None
    _mfplat = ctypes.OleDLL("mfplat")
    _d3d11 = ctypes.WinDLL("d3d11")

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_uuid(cls, u: str) -> "_GUID":
            g = uuid.UUID(u)
            d4 = (ctypes.c_ubyte * 8).from_buffer_copy(g.bytes[8:])
            return cls(g.time_low, g.time_mid, g.time_hi_version, d4)

        def to_str(self) -> str:
            b = bytes([
                (self.Data1 >> 24) & 0xFF, (self.Data1 >> 16) & 0xFF,
                (self.Data1 >> 8) & 0xFF, self.Data1 & 0xFF,
                (self.Data2 >> 8) & 0xFF, self.Data2 & 0xFF,
                (self.Data3 >> 8) & 0xFF, self.Data3 & 0xFF,
                *self.Data4,
            ])
            return str(uuid.UUID(bytes=b))

    def _fourcc_guid(fourcc: str) -> _GUID:
        val = int.from_bytes(fourcc.encode("ascii"), "little")
        return _GUID(
            val, 0x0000, 0x0010,
            (ctypes.c_ubyte * 8)(0x80, 0x00, 0x00, 0xAA, 0x00, 0x38, 0x9B, 0x71),
        )

    class _D3D11_TEXTURE2D_DESC(ctypes.Structure):
        _fields_ = [
            ("Width", wintypes.UINT),
            ("Height", wintypes.UINT),
            ("MipLevels", wintypes.UINT),
            ("ArraySize", wintypes.UINT),
            ("Format", wintypes.UINT),
            ("SampleCount", wintypes.UINT),
            ("SampleQuality", wintypes.UINT),
            ("Usage", wintypes.UINT),
            ("BindFlags", wintypes.UINT),
            ("CPUAccessFlags", wintypes.UINT),
            ("MiscFlags", wintypes.UINT),
        ]

    class _D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
        _fields_ = [
            ("pData", ctypes.c_void_p),
            ("RowPitch", wintypes.UINT),
            ("DepthPitch", wintypes.UINT),
        ]

    class _MFT_OUTPUT_DATA_BUFFER(ctypes.Structure):
        _fields_ = [
            ("dwStreamID", wintypes.DWORD),
            ("pSample", ctypes.c_void_p),
            ("dwStatus", wintypes.DWORD),
            ("pEvents", ctypes.c_void_p),
        ]

    class _MFT_OUTPUT_STREAM_INFO(ctypes.Structure):
        _fields_ = [
            ("dwFlags", wintypes.DWORD),
            ("cbSize", wintypes.DWORD),
            ("cbAlignment", wintypes.DWORD),
        ]

    _mfplat.MFTEnumEx.argtypes = [
        _GUID, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)), ctypes.POINTER(wintypes.UINT),
    ]
    _mfplat.MFTEnumEx.restype = ctypes.HRESULT

    _MFT_CATEGORY_VIDEO_DECODER = _GUID.from_uuid("d6c02d4b-6833-45b4-971a-05a4b04bab91")
    _IID_IMFTransform = _GUID.from_uuid("bf94c121-5b05-4e6f-8000-ba598961414d")
    _IID_ID3D10Multithread = _GUID.from_uuid("9B7E4E00-342C-4106-A19F-4F2704F689F0")
    _IID_IMFDXGIBuffer = _GUID.from_uuid("e7174cfa-1c9e-48b1-8866-626226bfc258")
    _IID_ID3D11Texture2D = _GUID.from_uuid("6f15aaf2-d208-4e89-9ab4-489535d34f9c")
    _MFT_FRIENDLY_NAME = _GUID.from_uuid("314ffbae-5b41-4c95-9c19-4e7d586face3")
    _MF_TRANSFORM_ASYNC = _GUID.from_uuid("f81a699a-649a-497d-8f73-29f7cedd6246")
    _MF_TRANSFORM_ASYNC_UNLOCK = _GUID.from_uuid("e5666d6b-3422-4eb6-a421-da7db1f8e207")
    _MF_LOW_LATENCY = _GUID.from_uuid("9c27891a-ed7a-40e1-88e8-b22727a024ee")
    # MFSampleExtension_FrameCorruption (mfapi.h). A successful ProcessOutput
    # may still carry a picture with concealed blocks.
    _FRAME_CORRUPTION = _GUID.from_uuid("b4dd4a8c-0beb-44c4-8b75-b02b913b04f0")
    _APERTURE = _GUID.from_uuid("d7388766-18fe-48c6-a177-ee894867c8c4")
    _TRANSFER = _GUID.from_uuid("5fb0fce9-be5c-4935-a811-ec838f8eed93")
    _PRIMARIES = _GUID.from_uuid("dbfbe4d7-0740-4ee0-8192-850ab0e21935")
    _MATRIX = _GUID.from_uuid("3e23d450-2c75-4d25-a00e-b91670d12327")
    _RANGE = _GUID.from_uuid("c21b8ee5-b956-4071-8daf-325edf5cab11")
    _MF_MT_MAJOR_TYPE = _GUID.from_uuid("48eba18e-f8c9-4687-bf11-0a74c9f96a8f")
    _MF_MT_SUBTYPE = _GUID.from_uuid("f7e34c9a-42e8-4714-b74b-cb29d72c35e5")
    _MF_MT_FRAME_SIZE = _GUID.from_uuid("1652c33d-d6b2-4012-b834-72030849a37d")
    _MFMediaType_Video = _GUID.from_uuid("73646976-0000-0010-8000-00AA00389B71")
    _SUBTYPE_HEVC = _fourcc_guid("HEVC")
    _OUTPUT_TYPES = {_fourcc_guid(name).to_str() for name in ("AYUV", "Y410")}

    _MF_VERSION = 0x00020070
    _MFT_ENUM_FLAG_ALL = 0x3F
    _MFT_MESSAGE_COMMAND_DRAIN = 0x00000001
    _MFT_MESSAGE_SET_D3D_MANAGER = 0x00000002
    _MFT_MESSAGE_NOTIFY_BEGIN_STREAMING = 0x10000000
    _MFT_MESSAGE_NOTIFY_START_OF_STREAM = 0x10000003
    _MFT_OUTPUT_STREAM_PROVIDES_SAMPLES = 0x100
    _HR_STREAM_CHANGE = -1072861855   # 0xC00D6D61
    _HR_NEED_MORE_INPUT = -1072861838  # 0xC00D6D72
    _D3D11_CREATE_DEVICE_VIDEO_SUPPORT = 0x800
    _D3D_DRIVER_TYPE_HARDWARE = 1
    _D3D11_SDK_VERSION = 7
    _D3D11_USAGE_STAGING = 3
    _D3D11_CPU_ACCESS_READ = 0x20000
    _D3D11_MAP_READ = 1
    _DXGI_FORMAT_AYUV = 100
    _DXGI_FORMAT_Y410 = 101

    def _com_call(ptr: ctypes.c_void_p, idx: int, restype, *argtypes):
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[idx])

    def _release(ptr: Optional[ctypes.c_void_p]) -> None:
        if ptr and ptr.value:
            _com_call(ptr, 2, wintypes.ULONG)(ptr)
            ptr.value = None

    def _get_attr_string(attr_ptr: ctypes.c_void_p, guid: _GUID) -> Optional[str]:
        length = wintypes.UINT()
        try:
            _com_call(attr_ptr, 11, ctypes.HRESULT, ctypes.POINTER(_GUID), ctypes.POINTER(wintypes.UINT))(
                attr_ptr, ctypes.byref(guid), ctypes.byref(length)
            )
        except OSError:
            return None
        buf = ctypes.create_unicode_buffer(length.value + 1)
        _com_call(
            attr_ptr, 12, ctypes.HRESULT,
            ctypes.POINTER(_GUID), wintypes.LPWSTR, wintypes.UINT, ctypes.POINTER(wintypes.UINT),
        )(attr_ptr, ctypes.byref(guid), buf, length.value + 1, None)
        return buf.value

    def _get_attr_guid(attr_ptr: ctypes.c_void_p, guid: _GUID) -> Optional[_GUID]:
        val = _GUID()
        try:
            _com_call(attr_ptr, 10, ctypes.HRESULT, ctypes.POINTER(_GUID), ctypes.POINTER(_GUID))(
                attr_ptr, ctypes.byref(guid), ctypes.byref(val)
            )
            return val
        except OSError:
            return None

    def _get_attr_uint32(attr_ptr: ctypes.c_void_p, guid: _GUID) -> Optional[int]:
        val = wintypes.UINT()
        try:
            _com_call(attr_ptr, 7, ctypes.HRESULT, ctypes.POINTER(_GUID), ctypes.POINTER(wintypes.UINT))(
                attr_ptr, ctypes.byref(guid), ctypes.byref(val)
            )
            return val.value
        except OSError:
            return None


    def _display_area(mt):
        # MFVideoArea contains two MFOffsets (fraction, signed integer) and SIZE.
        area = (ctypes.c_int32 * 4)()
        try:
            _com_call(mt, 15, ctypes.HRESULT, ctypes.POINTER(_GUID), ctypes.c_void_p,
                      wintypes.UINT, ctypes.c_void_p)(
                mt, ctypes.byref(_APERTURE), area, ctypes.sizeof(area), None
            )
        except OSError:
            return None
        return area[0] >> 16, area[1] >> 16, area[2], area[3]


class _MFContext:
    """Owns the D3D11 device, IMFDXGIDeviceManager, and HEVCVideoExtension MFT."""

    def __init__(self) -> None:
        _mfplat.MFStartup(_MF_VERSION, 0)
        self.d3d_dev = ctypes.c_void_p()
        self.d3d_ctx = ctypes.c_void_p()
        self.dev_mgr = ctypes.c_void_p()
        self.mft = ctypes.c_void_p()
        self._color = {}
        self._staging: Optional[ctypes.c_void_p] = None
        self._staging_key: Optional[tuple[int, int, int]] = None
        try:
            self._init_d3d11()
            self._init_mft()
        except Exception:
            self.close()
            raise

    def _init_d3d11(self) -> None:
        hr = _d3d11.D3D11CreateDevice(
            None, _D3D_DRIVER_TYPE_HARDWARE, None, _D3D11_CREATE_DEVICE_VIDEO_SUPPORT,
            None, 0, _D3D11_SDK_VERSION,
            ctypes.byref(self.d3d_dev), None, ctypes.byref(self.d3d_ctx),
        )
        if hr < 0 or not self.d3d_dev.value:
            raise RuntimeError(f"D3D11CreateDevice failed: 0x{hr & 0xFFFFFFFF:08x}")
        mt = ctypes.c_void_p()
        try:
            _com_call(self.d3d_dev, 0, ctypes.HRESULT, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
                self.d3d_dev, ctypes.byref(_IID_ID3D10Multithread), ctypes.byref(mt)
            )
            # ID3D10Multithread::SetMultithreadProtected for shared D3D access.
            _com_call(mt, 5, wintypes.BOOL, wintypes.BOOL)(mt, True)
        finally:
            _release(mt)

        reset_token = wintypes.UINT()
        _mfplat.MFCreateDXGIDeviceManager(ctypes.byref(reset_token), ctypes.byref(self.dev_mgr))
        _com_call(self.dev_mgr, 7, ctypes.HRESULT, ctypes.c_void_p, wintypes.UINT)(
            self.dev_mgr, self.d3d_dev, reset_token.value
        )

    def _init_mft(self) -> None:
        activates = ctypes.POINTER(ctypes.c_void_p)()
        count = wintypes.UINT()
        _mfplat.MFTEnumEx(
            _MFT_CATEGORY_VIDEO_DECODER, _MFT_ENUM_FLAG_ALL,
            None, None, ctypes.byref(activates), ctypes.byref(count),
        )
        try:
            for i in range(count.value):
                act = ctypes.c_void_p(activates[i])
                try:
                    if not self.mft.value and _get_attr_string(act, _MFT_FRIENDLY_NAME) == "HEVCVideoExtension":
                        _com_call(act, 33, ctypes.HRESULT, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
                            act, ctypes.byref(_IID_IMFTransform), ctypes.byref(self.mft)
                        )
                finally:
                    _release(act)
        finally:
            if activates:
                _ole32.CoTaskMemFree(activates)

        if not self.mft.value:
            raise RuntimeError("HEVCVideoExtension MFT not found")

        attrs = ctypes.c_void_p()
        try:
            _com_call(self.mft, 8, ctypes.HRESULT, ctypes.POINTER(ctypes.c_void_p))(self.mft, ctypes.byref(attrs))
            if attrs.value:
                if _get_attr_uint32(attrs, _MF_TRANSFORM_ASYNC):
                    _com_call(attrs, 21, ctypes.HRESULT, ctypes.POINTER(_GUID), wintypes.UINT)(
                        attrs, ctypes.byref(_MF_TRANSFORM_ASYNC_UNLOCK), 1
                    )
                try:
                    _com_call(attrs, 21, ctypes.HRESULT, ctypes.POINTER(_GUID), wintypes.UINT)(
                        attrs, ctypes.byref(_MF_LOW_LATENCY), 1
                    )
                except OSError:
                    pass
        except OSError:
            pass
        finally:
            _release(attrs)

        _com_call(self.mft, 23, ctypes.HRESULT, wintypes.UINT, ctypes.c_void_p)(
            self.mft, _MFT_MESSAGE_SET_D3D_MANAGER, self.dev_mgr
        )

        in_mt = ctypes.c_void_p()
        _mfplat.MFCreateMediaType(ctypes.byref(in_mt))
        try:
            _com_call(in_mt, 24, ctypes.HRESULT, ctypes.POINTER(_GUID), ctypes.POINTER(_GUID))(
                in_mt, ctypes.byref(_MF_MT_MAJOR_TYPE), ctypes.byref(_MFMediaType_Video)
            )
            _com_call(in_mt, 24, ctypes.HRESULT, ctypes.POINTER(_GUID), ctypes.POINTER(_GUID))(
                in_mt, ctypes.byref(_MF_MT_SUBTYPE), ctypes.byref(_SUBTYPE_HEVC)
            )
            # Initial placeholder. The SPS triggers STREAM_CHANGE before output.
            _com_call(in_mt, 22, ctypes.HRESULT, ctypes.POINTER(_GUID), ctypes.c_uint64)(
                in_mt, ctypes.byref(_MF_MT_FRAME_SIZE), (160 << 32) | 160
            )
            _com_call(self.mft, 15, ctypes.HRESULT, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)(
                self.mft, 0, in_mt, 0
            )
        finally:
            _release(in_mt)

        self._negotiate_output_type(require_444=False)
        self._refresh_stream_info()
        _com_call(self.mft, 23, ctypes.HRESULT, wintypes.UINT, ctypes.c_void_p)(
            self.mft, _MFT_MESSAGE_NOTIFY_BEGIN_STREAMING, None
        )
        _com_call(self.mft, 23, ctypes.HRESULT, wintypes.UINT, ctypes.c_void_p)(
            self.mft, _MFT_MESSAGE_NOTIFY_START_OF_STREAM, None
        )

    def _negotiate_output_type(self, *, require_444: bool = True) -> None:
        first_omt: Optional[ctypes.c_void_p] = None
        chosen: Optional[ctypes.c_void_p] = None
        idx = 0
        try:
            while True:
                omt = ctypes.c_void_p()
                try:
                    _com_call(
                        self.mft, 14, ctypes.HRESULT,
                        wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
                    )(self.mft, 0, idx, ctypes.byref(omt))
                except OSError:
                    break
                sub = _get_attr_guid(omt, _MF_MT_SUBTYPE)
                if require_444 and sub and sub.to_str() in _OUTPUT_TYPES and chosen is None:
                    chosen = omt
                elif first_omt is None:
                    first_omt = omt
                else:
                    _release(omt)
                idx += 1
            target = chosen if chosen is not None else first_omt
            if target is None or (require_444 and chosen is None):
                raise RuntimeError("HEVC transform has no compatible output type")
            # Translate Media Foundation enums to the AVColor values used by TileFrame.
            self._area = _display_area(target)
            bt2020 = _get_attr_uint32(target, _PRIMARIES) == 9
            matrix = _get_attr_uint32(target, _MATRIX)
            self._color = dict(
                color_range=1 if _get_attr_uint32(target, _RANGE) == 2 else 2,
                color_primaries=9 if bt2020 else 1,
                colorspace=9 if matrix in (4, 5) or (not matrix and bt2020) else 1,
                color_trc={15: 16, 16: 18}.get(_get_attr_uint32(target, _TRANSFER), 1),
            )
            _com_call(self.mft, 16, ctypes.HRESULT, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)(
                self.mft, 0, target, 0
            )
        finally:
            if chosen is not None:
                _release(chosen)
            if first_omt is not None:
                _release(first_omt)

    def _refresh_stream_info(self) -> None:
        osi = _MFT_OUTPUT_STREAM_INFO()
        _com_call(self.mft, 7, ctypes.HRESULT, wintypes.DWORD, ctypes.POINTER(_MFT_OUTPUT_STREAM_INFO))(
            self.mft, 0, ctypes.byref(osi)
        )
        if not osi.dwFlags & _MFT_OUTPUT_STREAM_PROVIDES_SAMPLES:
            raise RuntimeError("HEVC transform did not provide D3D11 surfaces")

    def feed_sample(self, payload: bytes, pts: int) -> None:
        sample = ctypes.c_void_p()
        buf = ctypes.c_void_p()
        _mfplat.MFCreateSample(ctypes.byref(sample))
        try:
            _mfplat.MFCreateMemoryBuffer(len(payload), ctypes.byref(buf))
            ptr = ctypes.c_void_p()
            _com_call(
                buf, 3, ctypes.HRESULT,
                ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
            )(buf, ctypes.byref(ptr), None, None)
            ctypes.memmove(ptr, payload, len(payload))
            _com_call(buf, 4, ctypes.HRESULT)(buf)
            _com_call(buf, 6, ctypes.HRESULT, wintypes.DWORD)(buf, len(payload))
            _com_call(sample, 42, ctypes.HRESULT, ctypes.c_void_p)(sample, buf)
            _com_call(sample, 36, ctypes.HRESULT, ctypes.c_int64)(sample, pts)
            _com_call(self.mft, 24, ctypes.HRESULT, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)(
                self.mft, 0, sample, 0
            )
        finally:
            _release(buf)
            _release(sample)

    def drain(self) -> None:
        _com_call(self.mft, 23, ctypes.HRESULT, wintypes.UINT, ctypes.c_void_p)(
            self.mft, _MFT_MESSAGE_COMMAND_DRAIN, None
        )

    def pull_output(self) -> tuple[int, Optional[ctypes.c_void_p]]:
        """Call ProcessOutput; returns `(hr, pSample)` (caller must `_release(pSample)`)."""
        odb = _MFT_OUTPUT_DATA_BUFFER()
        status = wintypes.DWORD()
        hr = _com_call(
            self.mft, 25, ctypes.c_int32,
            wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_MFT_OUTPUT_DATA_BUFFER), ctypes.POINTER(wintypes.DWORD),
        )(self.mft, 0, 1, ctypes.byref(odb), ctypes.byref(status))
        if odb.pEvents:
            _release(ctypes.c_void_p(odb.pEvents))
        if hr == _HR_STREAM_CHANGE:
            self._negotiate_output_type(require_444=True)
            self._refresh_stream_info()
            return hr, None
        if hr < 0 or not odb.pSample:
            return hr, None
        return 0, ctypes.c_void_p(odb.pSample)

    def sample_pts(self, sample: ctypes.c_void_p) -> Optional[int]:
        t = ctypes.c_int64()
        try:
            _com_call(sample, 35, ctypes.HRESULT, ctypes.POINTER(ctypes.c_int64))(sample, ctypes.byref(t))
            return t.value
        except OSError:
            return None

    def read_tile(self, sample: ctypes.c_void_p) -> Optional[TileFrame]:
        """Extract AYUV or Y410 from an `IMFSample` into planar `TileFrame`."""
        ob = ctypes.c_void_p()
        _com_call(sample, 40, ctypes.HRESULT, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(
            sample, 0, ctypes.byref(ob)
        )
        try:
            dxgi_buf = ctypes.c_void_p()
            try:
                _com_call(ob, 0, ctypes.HRESULT, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
                    ob, ctypes.byref(_IID_IMFDXGIBuffer), ctypes.byref(dxgi_buf)
                )
            except OSError:
                return None
            src_tex = ctypes.c_void_p()
            subidx = wintypes.UINT()
            try:
                _com_call(dxgi_buf, 3, ctypes.HRESULT, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
                    dxgi_buf, ctypes.byref(_IID_ID3D11Texture2D), ctypes.byref(src_tex)
                )
                _com_call(dxgi_buf, 4, ctypes.HRESULT, ctypes.POINTER(wintypes.UINT))(
                    dxgi_buf, ctypes.byref(subidx)
                )
            finally:
                _release(dxgi_buf)
            try:
                desc = _D3D11_TEXTURE2D_DESC()
                _com_call(src_tex, 10, None, ctypes.POINTER(_D3D11_TEXTURE2D_DESC))(src_tex, ctypes.byref(desc))
                if desc.Format not in (_DXGI_FORMAT_AYUV, _DXGI_FORMAT_Y410):
                    return None
                w, h = desc.Width, desc.Height
                key = (w, h, desc.Format)
                if self._staging_key != key:
                    _release(self._staging)
                    sdesc = _D3D11_TEXTURE2D_DESC(
                        w, h, 1, 1, desc.Format, 1, 0,
                        _D3D11_USAGE_STAGING, 0, _D3D11_CPU_ACCESS_READ, 0,
                    )
                    staging = ctypes.c_void_p()
                    _com_call(
                        self.d3d_dev, 5, ctypes.HRESULT,
                        ctypes.POINTER(_D3D11_TEXTURE2D_DESC), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
                    )(self.d3d_dev, ctypes.byref(sdesc), None, ctypes.byref(staging))
                    self._staging = staging
                    self._staging_key = key

                _com_call(
                    self.d3d_ctx, 46, None,
                    ctypes.c_void_p, wintypes.UINT, wintypes.UINT, wintypes.UINT, wintypes.UINT,
                    ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p,
                )(self.d3d_ctx, self._staging, 0, 0, 0, 0, src_tex, subidx.value, None)

                mapped = _D3D11_MAPPED_SUBRESOURCE()
                _com_call(
                    self.d3d_ctx, 14, ctypes.HRESULT,
                    ctypes.c_void_p, wintypes.UINT, wintypes.UINT, wintypes.UINT,
                    ctypes.POINTER(_D3D11_MAPPED_SUBRESOURCE),
                )(self.d3d_ctx, self._staging, 0, _D3D11_MAP_READ, 0, ctypes.byref(mapped))
                try:
                    raw = (ctypes.c_ubyte * (mapped.RowPitch * h)).from_address(mapped.pData)
                    pixels = np.ndarray((h, w), dtype="<u4", buffer=raw, strides=(mapped.RowPitch, 4))
                    if self._area:
                        x, y, width, height = self._area
                        if 0 <= x < x + width <= w and 0 <= y < y + height <= h:
                            pixels = pixels[y:y + height, x:x + width]
                    return _unpack_texture(pixels, desc.Format == _DXGI_FORMAT_Y410, self._color)
                finally:
                    _com_call(self.d3d_ctx, 15, None, ctypes.c_void_p, wintypes.UINT)(self.d3d_ctx, self._staging, 0)
            finally:
                _release(src_tex)
        finally:
            _release(ob)

    def close(self) -> None:
        _release(self._staging)
        self._staging = None
        self._staging_key = None
        _release(self.mft)
        _release(self.dev_mgr)
        _release(self.d3d_ctx)
        _release(self.d3d_dev)
        _mfplat.MFShutdown()


def _unpack_texture(pixels, ten_bit, color):
    h, w = pixels.shape
    if ten_bit:
        # Y410 packs U, Y, V, A from least to most significant bits.
        # Write directly to 16-bit planes, avoiding full-size 32-bit temporaries.
        def plane(shift):
            out = np.empty((h, w), dtype="<u2")
            np.right_shift(pixels, shift, out=out, casting="unsafe")
            out &= 1023
            return memoryview(out).cast("B").toreadonly()
        y, u, v = plane(10), plane(0), plane(20)
    else:
        # AYUV in little-endian memory is V, U, Y, A.
        channels = pixels.view(np.uint8).reshape(h, w, 4)
        y, u, v = (memoryview(channels[:, :, i].copy()).cast("B").toreadonly() for i in (2, 1, 0))
    stride = w * (2 if ten_bit else 1)
    return TileFrame(y, u, v, w, h, stride, stride, w, h,
                     bit_depth=10 if ten_bit else 8, **color)


def _outputs(ctx, skip_readback=None):
    while True:
        hr, sample = ctx.pull_output()
        if hr == _HR_STREAM_CHANGE:
            continue
        if hr == _HR_NEED_MORE_INPUT:
            return
        if hr or not sample:
            raise RuntimeError(f"HEVC ProcessOutput failed: 0x{hr & 0xffffffff:08x}")
        try:
            pts = ctx.sample_pts(sample)
            if _get_attr_uint32(sample, _FRAME_CORRUPTION):
                tile = None
            elif skip_readback and skip_readback(pts):
                continue
            else:
                tile = ctx.read_tile(sample)
                if tile is None:
                    raise RuntimeError("Expected a D3D11 AYUV or Y410 texture")
        finally:
            _release(sample)
        yield pts, tile


def _probe():
    _ole32.CoInitializeEx(None, 0)
    try:
        ctx = _MFContext()
        try:
            # Require immediate output. A buffered IDR can trip the session
            # watchdog on an idle desktop where no second picture arrives.
            ctx.feed_sample(_HEVC444_SAMPLE, 1)
            return any(pts == 1 and tile is not None and tile.is_yuv444 for pts, tile in _outputs(ctx))
        finally:
            ctx.close()
    finally:
        _ole32.CoUninitialize()


@lru_cache(maxsize=1)
def available() -> bool:
    if not _IS_WIN32 or os.environ.get("ISS_MF_HEVC444") == "0":
        return False
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(_probe).result()
    except Exception as exc:
        log.info("Media Foundation HEVC probe failed: %s", exc)
        return False


@dataclass
class _MFSlot:
    frame: Optional[TileFrame] = None
    seq: int = 0
    count: int = 0
    queued: int = 0
    skipped: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


class MFHevcDecoder:
    """Keep COM, transform and D3D11 readback on one worker off the RTP thread."""

    hw_accel = "mf-d3d11"
    decode_queue_cap = 8
    _rps_tracker = None

    def __init__(self, num_tiles: int, *, enable_quality_gate=True,
                 on_frame_published: Optional[Callable[[int], None]] = None):
        if not _IS_WIN32:
            raise RuntimeError("Media Foundation requires Windows")
        self.num_tiles = num_tiles
        self._gate = FrameQualityGate(num_tiles, enabled=enable_quality_gate)
        self._tiles = [_MFSlot() for _ in range(num_tiles)]
        self.last_clean_donl = [None] * num_tiles
        self.nalu_counts_per_tile = [{} for _ in self._tiles]
        self._on_frame_published = on_frame_published
        self._params = b""
        self._need_params = True
        self._have_keyframe = False
        self._seq = 0
        self._pending = {}
        self.decode_latency_ms = 0.0
        self.decode_queue_depth = self.decode_queue_drops = 0
        self._lock = threading.Lock()
        self._closed = False
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mf-hevc")
        try:
            self._worker.submit(self._open).result()
        except Exception:
            self._worker.shutdown()
            raise

    def _open(self):
        _ole32.CoInitializeEx(None, 0)
        try:
            self._ctx = _MFContext()
        except Exception:
            _ole32.CoUninitialize()
            raise

    def _sync(self, fn, *args):
        with self._lock:
            if self._closed:
                return
            future = self._worker.submit(fn, *args)
        return future.result()

    def set_params(self, vps, sps, all_pps):
        sets = [vps, sps, *(all_pps or {}).values()]
        self._sync(self._configure, b"".join(b"\0\0\0\1" + bytes(p) for p in sets if p))

    def _configure(self, params):
        self._params = params
        self._need_params = True

    def start(self):
        pass  # Worker starts during construction so registry fallback can catch setup errors.

    def restart(self):
        self._sync(self._restart)

    def _restart(self):
        ctx = _MFContext()
        self._ctx.close()
        self._ctx = ctx
        self._pending.clear()
        self._have_keyframe = False
        self._need_params = True
        self.last_clean_donl = [None] * self.num_tiles
        self._gate.reset()
        for slot in self._tiles:
            with slot.lock:
                slot.frame = None
                slot.skipped = 0

    def feed_burst(self, tile_nalu_cache):
        for ti, nalu in iter_burst_nalus(tile_nalu_cache):
            self._sync(self._decode, bytes(nalu), ti, None)

    def feed_nalu(self, nalu, tile_idx, donl=None):
        if not nalu or not 0 <= tile_idx < self.num_tiles or ((nalu[0] >> 1) & 63) >= 32:
            return
        with self._lock:
            if self._closed:
                return
            if self.decode_queue_depth >= self.decode_queue_cap:
                self.decode_queue_drops += 1
                if self.decode_queue_drops in (1, 10) or self.decode_queue_drops % 100 == 0:
                    log.warning("MF HEVC input queue full: %d drops", self.decode_queue_drops)
                self._gate.mark_decode_error(tile_idx)
                return
            self.decode_queue_depth += 1
            self._tiles[tile_idx].queued += 1
            self._worker.submit(self._run, bytes(nalu), tile_idx, donl)

    def _run(self, nalu, ti, donl):
        try:
            self._decode(nalu, ti, donl)
        except Exception as exc:
            self._gate.mark_decode_error(ti)
            log.warning("Media Foundation HEVC decode failed: %s", exc)
        finally:
            with self._lock:
                self.decode_queue_depth -= 1
                self._tiles[ti].queued -= 1

    def _decode(self, nalu, ti, donl):
        if not nalu or not 0 <= ti < self.num_tiles:
            return
        kind = (nalu[0] >> 1) & 63
        counts = self.nalu_counts_per_tile[ti]
        counts[kind] = counts.get(kind, 0) + 1
        if kind >= 32:
            return
        keyframe = kind in IDR_RANGE
        if not keyframe and not self._have_keyframe:
            return
        if keyframe:
            log.info("MF HEVC keyframe: tile=%d size=%d depth=%d drops=%d",
                     ti, len(nalu), self.decode_queue_depth, self.decode_queue_drops)
        prefix = self._params if self._need_params or keyframe else b""
        self._seq += 1
        pts = self._seq
        start = time.monotonic()
        self._ctx.feed_sample(prefix + b"\0\0\0\1" + nalu, pts)
        self._need_params = False
        if keyframe:
            self._have_keyframe = True
        self._pending[pts] = (ti, donl, start, keyframe)
        self._pending.pop(pts - 128, None)
        self._publish()

    def _skip_readback(self, pts):
        # Always decode every reference. Under burst load, avoid mapping and
        # unpacking a superseded texture when more updates for this tile are
        # waiting. Keep the first, keyframes, at least every other, and the tail.
        entry = self._pending.get(pts)
        if entry is None:
            return True
        ti, _, _, keyframe = entry
        slot = self._tiles[ti]
        if not keyframe and slot.count and slot.queued >= 4 and not slot.skipped:
            slot.skipped += 1
            del self._pending[pts]
            return True
        return False

    def _publish(self):
        for pts, tile in _outputs(self._ctx, self._skip_readback):
            entry = self._pending.pop(pts, None)
            if entry is None:
                continue
            ti, donl, start, keyframe = entry
            if tile is None:
                log.warning("MF HEVC rejected corrupt picture: tile=%d pts=%d", ti, pts)
                self._gate.mark_decode_error(ti)
                continue
            if keyframe:
                self._gate.mark_shared_idr()
            slot = self._tiles[ti]
            with slot.lock:
                if pts <= slot.seq:
                    continue
                slot.skipped = 0
                slot.frame = tile
                slot.seq = pts
                slot.count += 1
            self.last_clean_donl[ti] = donl
            self._gate.mark_clean(ti)
            elapsed_ms = (time.monotonic() - start) * 1000
            self.decode_latency_ms = 0.9 * self.decode_latency_ms + 0.1 * elapsed_ms
            if self._on_frame_published:
                self._on_frame_published(ti)

    def get_frame(self, tile_idx):
        slot = self._tiles[tile_idx]
        with slot.lock:
            frame, slot.frame = slot.frame, None
            return frame

    def consume_fir_request(self):
        return self._gate.consume_fir_request()

    def tile_state(self, tile_idx):
        return self._gate.tile_state(tile_idx)

    @property
    def good_counts(self):
        return [slot.count for slot in self._tiles]

    @property
    def clean_counts(self):
        return self.good_counts

    @property
    def bad_tiles(self):
        return self._gate.bad_tiles

    def flush(self):
        self._sync(self._flush)

    def _flush(self):
        self._ctx.drain()
        self._publish()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            future = self._worker.submit(self._close)
        self._worker.shutdown()
        future.result()

    def _close(self):
        try:
            self._ctx.close()
        finally:
            _ole32.CoUninitialize()
